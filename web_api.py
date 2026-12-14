"""HTTP endpoints for the web front end.

The page is the same assistant as the Telegram bot, for people who don't use
Telegram.
"""
import logging
import math
import re
from pathlib import Path
from datetime import date, datetime, time, timedelta, timezone
from typing import Literal, Optional

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

import analysis_constants as constants
import app_config
import area
import assistant
import background_photo_picker
import db_connector as db
import media_bucket
import met_alerts
import near_term_forecast
import nve_warnings
import requested_areas
import retrieve_complete_forecast as rcf
import web_push
import yr_requests

log = logging.getLogger(__name__)

router = APIRouter(prefix="/api")

DEFAULT_AREA = area.areas[constants.default_area_id]


def resolve_area(area_id: Optional[int]) -> area.Area:
    if area_id is None:
        return DEFAULT_AREA
    chosen = area.areas.get(area_id)
    if chosen is None:
        raise HTTPException(status_code=400, detail=f"Unknown area {area_id}.")
    return chosen


class SubscriptionKeys(BaseModel):
    p256dh: str
    auth: str


class Subscription(BaseModel):
    endpoint: str = Field(min_length=1)
    keys: SubscriptionKeys
    area: Optional[int] = None


class AreaChange(BaseModel):
    endpoint: str = Field(min_length=1)
    area: int


class RainAlertChange(BaseModel):
    endpoint: str = Field(min_length=1)
    enabled: bool


class MorningTimeChange(BaseModel):
    endpoint: str = Field(min_length=1)
    time: str


class WeekendMorningChange(BaseModel):
    endpoint: str = Field(min_length=1)
    enabled: bool


class SunsetRating(BaseModel):
    endpoint: str = Field(min_length=1)
    for_date: date
    rating: Literal["grey", "ok", "pretty", "stunning"]


class Unsubscribe(BaseModel):
    endpoint: str = Field(min_length=1)


class Coordinates(BaseModel):
    latitude: float = Field(ge=-90, le=90)
    longitude: float = Field(ge=-180, le=180)


def _hour(value: time) -> str:
    return value.strftime("%H:%M")


def _number(value) -> Optional[float]:
    return None if value is None else float(value)


def _temperature(value) -> Optional[int]:
    return None if value is None else assistant.round_temperature(value)


WEATHER_ICON_DIR = Path(__file__).resolve().parent / "static" / "icons" / "weather-icons"


ALERT_ICON_DIR = Path(__file__).resolve().parent / "static" / "icons" / "weather-alert-icons"
# best-effort matching of MET's eventAwarenessName to an icon
ALERT_ICON_ALIASES = {"gale": "wind", "icing": "ice", "blowingsnow": "snow", "snowice": "snow",
                      "thunderstorm": "lightning", "flooding": "flood"}


def _alert_icon(alert: met_alerts.Alert) -> str:
    if alert.severity == "Extreme":
        return "/icons/weather-alert-icons/icon-warning-extreme.svg"
    awareness = alert.kind.replace("-", "")
    for name in (alert.event, ALERT_ICON_ALIASES.get(alert.event),
                 awareness, ALERT_ICON_ALIASES.get(awareness), "generic"):
        if name and (ALERT_ICON_DIR / f"icon-warning-{name}-{alert.color}.svg").is_file():
            return f"/icons/weather-alert-icons/icon-warning-{name}-{alert.color}.svg"
    return "/icons/weather-alert-icons/icon-warning-generic-yellow.svg"


def _symbol_icon(symbol_code: Optional[str]) -> Optional[str]:
    if not symbol_code:
        return None
    if not (WEATHER_ICON_DIR / f"{symbol_code}.png").is_file():
        log.warning("No weather icon for symbol_code %r", symbol_code)
        return None
    return f"/icons/weather-icons/{symbol_code}.png"


FIRST_PERIOD_HOUR = time(5)


def _period_hours(
    hourly_temperatures: dict, start: time, end: Optional[time], current_hour: Optional[time],
    weather_by_hour: dict[time, dict],
) -> list[dict]:
    return [
        {"label": hour.strftime("%H"), "temperature": _temperature(temperature), "weather": weather_by_hour[hour]}
        for hour, temperature in sorted(hourly_temperatures.items())
        if start <= hour and (end is None or hour < end) and hour != current_hour
    ]


def _weather_for_hour_boxes(report: assistant.ForecastReport) -> dict[time, dict]:
    sunrise = report["sunrise_sunset"]["sunrise_time"]
    sunset = report["sunrise_sunset"]["sunset_time"]
    likely_hours = set(report["precipitation_high"])
    wet_hours = likely_hours | set(report["precipitation_possible"]) | set(report["precipitation_window_hours"])
    wet_kind = report["precipitation"]["name"]
    if wet_kind not in ("rain", "sleet", "snow"):
        wet_kind = "rain"
    unsure_below_mm = constants.rain_starting_rate if wet_kind == "rain" else 0.2

    weather_by_hour = {}
    for hour_number in range(24):
        hour = time(hour_number)

        sky = None
        if hour in report["sunny_times"]:
            sky = "sun"
        if hour in report["overcast_times"]:
            sky = "cloudy"

        amount = float(report["precipitation_amounts"].get(hour, 0.0))
        amount_text = None
        if hour in wet_hours:
            amount_text = f"{amount:.1f} mm" if amount >= 0.05 else "<0.1 mm"

        wind = None
        reading = report["wind_by_hour"].get(hour)
        if reading is not None and reading.speed is not None:
            wind = {
                "speed": round(float(reading.speed)),
                "gust": None if reading.gust is None else round(float(reading.gust)),
                "strong_gust": reading.gust is not None and float(reading.gust) >= constants.strong_gust_speed,
                "degrees": None if reading.direction is None else round(float(reading.direction)),
                "strength": constants.wind_strength(reading.speed, reading.gust, reading.percentile_90),
            }

        weather_by_hour[hour] = {
            "night": assistant.daylight_minutes(hour_number, hour_number, sunrise, sunset) < 30,
            "sky": sky,
            "precipitation": wet_kind if hour in wet_hours else None,
            "unsure": hour in wet_hours and (hour not in likely_hours or amount < unsure_below_mm),
            "amount": amount_text,
            "wind": wind,
        }
    return weather_by_hour


def _windiest_hour_wind(hours: list[dict]) -> Optional[dict]:
    winds = [hour["weather"]["wind"] for hour in hours if hour["weather"]["wind"] is not None]
    strength_order = [constants.CALM, constants.MODERATE, constants.STRONG]
    return max(winds, key=lambda wind: (strength_order.index(wind["strength"]), wind["speed"]), default=None)


def forecast_payload(report: assistant.ForecastReport) -> dict:
    periods = assistant.temperature_periods
    starts = [FIRST_PERIOD_HOUR] + [until for _, _, until in periods[:-1]]
    ends = [until for _, _, until in periods[:-1]] + [None]
    weather_by_hour = _weather_for_hour_boxes(report)
    temperatures = {}
    for start, end, (label, key, _) in zip(starts, ends, periods):
        hours = _period_hours(report["hourly_temperatures"], start, end, report["from_hour"], weather_by_hour)
        if key in report["temperatures"] and hours:
            temperatures[key] = {
                "label": label,
                "temperature": _temperature(report["temperatures"][key]["avg_temperature"]),
                "icon": _symbol_icon(report["temperatures"][key].get("symbol_code")),
                "hours": hours,
                "wind": _windiest_hour_wind(hours),
            }

    # visible for 21-05
    night = report["night"]
    if night:
        night_hours = _period_hours(night["hourly_temperatures"], time(0), None, report["from_hour"], weather_by_hour)
        night_tile = {
            "label": "Night",
            "temperature": _temperature(night["avg_temperature"]),
            "icon": _symbol_icon(night["symbol_code"]),
            # after 21 these are tomorrow's hours: today's weather for them is cut off, so only "night" is set
            "hours": night_hours,
            "wind": _windiest_hour_wind(night_hours),
        }
        after_midnight = report["local_now"].hour < 5
        temperatures = {"night": night_tile, **temperatures} if after_midnight else {**temperatures, "night": night_tile}

    wind = [
        {
            "hour": _hour(hour),
            "speed": _number(reading.speed),
            "gust": _number(reading.gust),
            "strength": constants.wind_strength(
                reading.speed, reading.gust, reading.percentile_90
            ),
        }
        for hour, reading in sorted(report["wind_by_hour"].items())
    ]

    current_conditions = report["right_now"]

    uv_index = report["uv_index"]
    greeting = assistant.get_greeting(report["local_now"].hour)
    conditions = assistant.conditions(
        report,
        min_moderate_run_hours=constants.min_significant_moderate_wind_run_hours,
        min_moderate_total_hours=constants.min_significant_moderate_wind_total_hours,
    )
    for condition in conditions:
        if condition.symbol:
            condition.icon = _symbol_icon(condition.symbol)
        for line in condition.details:
            if condition.kind != "wind":
                line["icon"] = _symbol_icon(line["symbol"])

    return {
        "area": area.areas[report["area_id"]].group_and_short_name()[1],
        "day": report["forecast_day"].isoformat(),
        "generated_at": report["local_now"].isoformat(),
        "updated_at": (
            None if report["forecast_checked_at"] is None
            else report["forecast_checked_at"].astimezone(report["local_now"].tzinfo).strftime("%H:%M")
        ),
        "greeting": greeting,
        "sky_colours": (
            None if report["right_now"] is None
            else assistant.sky_colours_for_title(
                report["local_now"], report["sunrise_sunset"]["sunrise_time"],
                report["sunrise_sunset"]["sunset_time"], report["right_now"]["symbol_code"],
            )
        ),
        "temperatures": temperatures,
        # None when the forecast table has no rows for the day yet
        "uv_index": None if uv_index is None else round(_number(uv_index)),
        "sunrise": _hour(report["sunrise_sunset"]["sunrise_time"]),
        "sunset": _hour(report["sunrise_sunset"]["sunset_time"]),
        "sunny_hours": [_hour(hour) for hour in sorted(report["sunny_times"])],
        "precipitation": {
            "kind": report["precipitation"]["name"],
            "emoji": report["precipitation"]["emoji_active"],
            "likely": [_hour(hour) for hour in sorted(report["precipitation_high"])],
            "possible": [_hour(hour) for hour in sorted(report["precipitation_possible"])],
            # set instead of the hour lists when the timing is unclear.
            "window_chance": (
                None
                if report["precipitation_window"] is None
                else round(_number(report["precipitation_window"]))
            ),
            "window_hours": [_hour(hour) for hour in report["precipitation_window_hours"]],
        },
        "wind": wind,
        "conditions": conditions,
        "now": (
            None if current_conditions is None
            else {**current_conditions, "icon": _symbol_icon(current_conditions["symbol_code"])}
        ),
    }


@router.get("/forecast")
def get_forecast(area: Optional[int] = None, day: str = "today", clock: Literal["12", "24"] = "24") -> dict:
    if day not in ("today", "tomorrow"):
        raise HTTPException(status_code=400, detail="day must be 'today' or 'tomorrow'.")
    chosen = resolve_area(area)
    clock_token = assistant.clock_format.set(clock)
    try:
        payload = forecast_payload(assistant.forecast_for_area(chosen, day=day))
    finally:
        assistant.clock_format.reset(clock_token)
    week = assistant.week_preview(chosen)
    payload["week"] = [
        {
            "label": preview["day"].strftime("%a"),
            "temperature": _temperature(preview["avg_temperature"]),
            "low": _temperature(preview["night_low"]),
            "icon": _symbol_icon(
                preview["symbol_code"]
                if (WEATHER_ICON_DIR / f"{preview['symbol_code']}.png").is_file()
                else preview["symbol_code"] + "_day"
            ),
        }
        for preview in week
    ]

    alert_days = {}
    for preview in week:
        for alert in met_alerts.alerts_for(chosen, preview["day"]) + nve_warnings.warnings_for(chosen, preview["day"]):
            days = alert_days.setdefault((alert.name, _alert_icon(alert)), [])
            if preview["day"] not in days:
                days.append(preview["day"])
    clock_token = assistant.clock_format.set(clock)
    try:
        payload["week_summary"] = assistant.week_conditions(week)
    finally:
        assistant.clock_format.reset(clock_token)
    for (name, icon), days in alert_days.items():
        payload["week_summary"].append(
            assistant.WeatherCondition(
                kind="alert", emoji="⚠️", icon=icon, text=f"{name} {assistant.days_text(days, week[0]['day'])}"))
    return payload


@router.get("/near-term-forecast")
def get_near_term_forecast(area: Optional[int] = None) -> dict:
    chosen = resolve_area(area)
    series = near_term_forecast.latest_series(chosen)
    if series is not None:
        series = near_term_forecast.without_past_steps(series, datetime.now(timezone.utc))
    return near_term_forecast.page_payload(series, chosen, assistant.precipitation_kind_next_hours(chosen))


@router.get("/background")
def get_background(area: Optional[int] = None, current: Optional[str] = None) -> dict:
    chosen = resolve_area(area)
    if not media_bucket.configured():
        return {"area": chosen.id, "name": None, "link": None, "video": None,
                "description": None, "credit": None, "accent": None, "accent_dark": None}
    local_now = chosen.region.now()
    symbol = db.hourly_symbols(chosen, local_now.date()).get(time(local_now.hour), "")
    sun_times = rcf.fetch_sunset_sunrise_for_area(chosen)
    links = media_bucket.background_links()
    name = background_photo_picker.pick_photo(
        links, symbol, local_now, sun_times["sunrise_time"], sun_times["sunset_time"], current
    )
    video_name = name.rpartition(".")[0] + ".mp4" if name else None
    details = media_bucket.photo_details().get(name, {}) if name else {}
    if not isinstance(details, dict):
        log.warning("photos.json entry for %s should be an object like {\"description\": ...}: %r", name, details)
        details = {}
    return {
        "area": chosen.id,
        "name": name,
        "link": links.get(name),
        "video": links.get(video_name),
        "description": details.get("description"),
        "credit": details.get("credit"),
        "accent": background_photo_picker.readable_colours(details.get("accent"), "#f4f6f8", name),
        "accent_dark": background_photo_picker.readable_colours(details.get("accent_dark"), "#141b26", name),
    }


@router.get("/areas")
def get_areas() -> dict:
    areas = []
    for area_obj in area.areas.values():
        group, short_name = area_obj.group_and_short_name()
        areas.append({"id": area_obj.id, "name": short_name, "group": group, "temporary": area_obj.temporary})

    areas.sort(key=lambda a: (a["group"] != "Oslo", a["group"], a["name"]))
    return {"default": DEFAULT_AREA.id, "areas": areas}


def _closest_area(latitude: float, longitude: float) -> tuple[area.Area, float]:
    closest, closest_km = None, math.inf
    for area_obj in area.areas.values():
        north_km = (area_obj.latitude - latitude) * 111.2
        east_km = (area_obj.longtitude - longitude) * 111.2 * math.cos(math.radians(latitude))
        distance_km = math.hypot(north_km, east_km)
        if distance_km < closest_km:
            closest, closest_km = area_obj, distance_km
    return closest, closest_km


@router.post("/closest-area")
def closest_area(place: Coordinates) -> dict:
    closest, closest_km = _closest_area(place.latitude, place.longitude)
    if closest_km > 5:
        return {"area": None}
    return {"area": closest.id, "area_name": closest.display_name, "distance_km": round(closest_km, 1)}

recent_location_requests: list[datetime] = []

@router.post("/location-request", status_code=201)
def request_location(place: Coordinates) -> dict:
    now = datetime.now(timezone.utc)
    recent_location_requests[:] = [at for at in recent_location_requests if at > now - timedelta(hours=1)]
    if len(recent_location_requests) >= 30:
        raise HTTPException(status_code=429, detail="Too many requests, try again later.")
    recent_location_requests.append(now)

    # rounded to about 1 km for privacy
    latitude, longitude = round(place.latitude, 2), round(place.longitude, 2)
    db.save_location_request(latitude, longitude)
    log.info("Location request stored")

    # more than 5 km from every area becomes a temporary area
    closest, closest_km = _closest_area(latitude, longitude)
    if closest_km > 5:
        added = requested_areas.add(latitude, longitude)
        if added:
            return {"status": "added", "area": added.id, "area_name": added.display_name}
    if closest_km <= 5:
        web_push.send_to_admins(
            "Closer location requested",
            f"{latitude}, {longitude}: {closest_km:.1f} km from {closest.display_name}",
        )
    return {"status": "requested"}


@router.get("/vapid-key")
def get_vapid_key() -> dict:
    """The browser needs this to subscribe, and it is public by design."""
    public_key = (app_config.web.get("vapid") or {}).get("public-key")
    if not public_key:
        raise HTTPException(
            status_code=503,
            detail="Push is not configured on this server (web.vapid in config.yml).",
        )
    return {"public_key": public_key}


@router.post("/subscribe", status_code=201)
def subscribe(subscription: Subscription) -> dict:
    chosen = resolve_area(subscription.area)
    db.save_web_subscription(
        subscription.endpoint,
        subscription.keys.p256dh,
        subscription.keys.auth,
        chosen,
    )
    log.info("Stored web push subscription for %s", chosen.display_name)
    return {"status": "subscribed", "area": chosen.id, "area_name": chosen.display_name, "temporary": chosen.temporary}


@router.post("/area")
def change_area(body: AreaChange) -> dict:
    chosen = resolve_area(body.area)
    if not db.update_web_subscription_area(body.endpoint, chosen):
        raise HTTPException(status_code=404, detail="No such subscription.")
    log.info("Web subscription moved to %s", chosen.display_name)
    return {"status": "updated", "area": chosen.id, "area_name": chosen.display_name, "temporary": chosen.temporary}


@router.post("/rain-alerts")
def change_rain_alerts(body: RainAlertChange) -> dict:
    if not db.set_rain_alerts(body.endpoint, body.enabled):
        raise HTTPException(status_code=404, detail="No such subscription.")
    log.info("Rain alerts %s for a web subscription",
             "enabled" if body.enabled else "disabled")
    return {"status": "updated", "rain_alerts": body.enabled}


@router.post("/morning-time")
def change_morning_time(body: MorningTimeChange) -> dict:
    chosen = next(
        (at for at in constants.morning_push_times if _hour(at) == body.time), None
    )
    if chosen is None:
        raise HTTPException(status_code=400, detail=f"Unsupported time {body.time!r}.")
    if not db.set_morning_push_at(body.endpoint, chosen):
        raise HTTPException(status_code=404, detail="No such subscription.")
    log.info("Web subscription morning push moved to %s", body.time)
    return {"status": "updated", "morning_push_at": body.time}


@router.post("/weekend-morning")
def change_weekend_morning(body: WeekendMorningChange) -> dict:
    if not db.set_weekend_morning_push(body.endpoint, body.enabled):
        raise HTTPException(status_code=404, detail="No such subscription.")
    log.info("Weekend morning push %s for a web subscription",
             "enabled" if body.enabled else "disabled")
    return {"status": "updated", "weekend_morning_push": body.enabled}


@router.post("/unsubscribe")
def unsubscribe(body: Unsubscribe) -> dict:
    db.delete_web_subscription(body.endpoint)
    log.info("Removed a web push subscription")
    return {"status": "unsubscribed"}


@router.post("/me")
def whoami(body: Unsubscribe) -> dict:
    subscription = db.find_web_subscription(body.endpoint)
    if subscription is not None:
        db.mark_web_subscription_seen(body.endpoint)
    return {
        "known": subscription is not None,
        "is_admin": bool(subscription and subscription.is_admin),
        "area": subscription.area if subscription else None,
        "rain_alerts": bool(subscription and subscription.rain_alerts),
        "morning_push_at": _hour(
            subscription.morning_push_at
            if subscription and subscription.morning_push_at
            else constants.default_morning_push_at
        ),
        "morning_push_options": [_hour(at) for at in constants.morning_push_times],
        "weekend_morning_push": subscription.weekend_morning_push if subscription else True,
    }


def _alert_duration_text(alert: met_alerts.Alert, local_now: datetime) -> str:
    today = local_now.date()
    tomorrow = today + timedelta(days=1)
    starts = alert.starts.astimezone(local_now.tzinfo)
    ends = alert.ends.astimezone(local_now.tzinfo)
    start_day = "today" if starts.date() == today else ("tomorrow" if starts.date() == tomorrow else f"{starts:%A}")
    end_day = "today" if ends.date() == today else ("tomorrow" if ends.date() == tomorrow else f"{ends:%A}")
    start_time, end_time = assistant.format_hour(starts), assistant.format_hour(ends)

    if starts <= local_now and ends.date() == today:
        text = f"until {end_time}"
    if starts <= local_now and ends.date() != today:
        text = f"until {end_day} {end_time}"
    if starts > local_now and starts.date() == ends.date():
        text = f"{start_day} {start_time}–{end_time}"
    if starts > local_now and starts.date() != ends.date():
        text = f"from {start_day} {start_time} until {end_day} {end_time}"
    return text[0].upper() + text[1:]


def _readable_instruction(text: str) -> list[dict]:
    skipped = ("municipalities", "stay informed", "keep yourself updated")
    items = []
    for paragraph in text.split("\n\n"):
        parts = re.split(r"(?:^|(?<=[.!?]\s))([A-Z][^.:!?]{1,60}):\s", paragraph.strip())
        pieces = [(None, parts[0])] + list(zip(parts[1::2], parts[2::2]))
        for title, body in pieces:
            sentences = re.split(r"(?<=[.!?])\s+", body.strip())
            kept = [sentence for sentence in sentences if sentence and not any(words in sentence.lower() for words in skipped)]
            if kept:
                items.append({"title": title, "text": " ".join(kept)})
    return items


@router.get("/warnings")
def get_warnings(area: Optional[int] = None, day: str = "today", clock: Literal["12", "24"] = "24") -> dict:
    if day not in ("today", "tomorrow"):
        raise HTTPException(status_code=400, detail="day must be 'today' or 'tomorrow'.")
    chosen = resolve_area(area)
    local_now = chosen.region.now()
    shown_day = local_now.date() + timedelta(days=1 if day == "tomorrow" else 0)
    alerts = met_alerts.alerts_for(chosen, shown_day) + nve_warnings.warnings_for(chosen, shown_day)
    alerts.sort(key=lambda alert: ("Extreme", "Severe", "Moderate").index(alert.severity))
    clock_token = assistant.clock_format.set(clock)
    try:
        warnings = [
            {
                "name": alert.name,
                "icon": _alert_icon(alert),
                "when": _alert_duration_text(alert, local_now),
                "instruction": _readable_instruction(alert.instruction),
                "color": alert.color,
            }
            for alert in alerts
        ]
    finally:
        assistant.clock_format.reset(clock_token)
    return {"warnings": warnings}


@router.post("/test-push")
def test_push(body: Unsubscribe) -> dict:
    # test push to debug
    subscription = db.find_web_subscription(body.endpoint)
    if subscription is None or not subscription.is_admin:
        raise HTTPException(status_code=403, detail="Not a test device.")

    delivered = web_push.send_to_subscription(
        subscription,
        "Test notification",
        "If you can read this, push works. ☆*: .｡. o(≧▽≦)o .｡.:*☆",
        tag="test",
    )
    if not delivered:
        raise HTTPException(
            status_code=502,
            detail="push rejected by service",
        )
    return {"status": "sent"}


@router.post("/sunset-rating")
def rate_sunset(body: SunsetRating) -> dict:
    subscription = db.find_web_subscription(body.endpoint)
    if subscription is None or not subscription.is_admin:
        raise HTTPException(status_code=403, detail="Admin only")
    chosen = resolve_area(subscription.area)
    if body.for_date > chosen.region.today():
        raise HTTPException(status_code=400, detail="No sunset yet")
    sun_times = yr_requests.get_sun_times(chosen, body.for_date)
    if sun_times is None:
        raise HTTPException(status_code=502, detail="Couldn't get the sunset time from MET")

    sunset = sun_times[1]
    forecast = db.sunset_forecast(chosen, sunset)
    verdict = None
    if forecast is not None:
        colourful = constants.is_colourful_sunset(
            forecast["clouds_low"], forecast["clouds_medium"], forecast["clouds_high"],
            forecast["fog"], forecast["precipitation_mm"],
        )
        verdict = "colourful" if colourful else "plain"
    db.save_sunset_rating(chosen.id, body.for_date, body.rating, forecast, verdict)
    log.info("Sunset on %s rated %s (forecast said %s)", body.for_date, body.rating, verdict)
    return {"status": "saved"}
