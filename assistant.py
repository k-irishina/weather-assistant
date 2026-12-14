import logging as log
from dataclasses import dataclass, field
import math
import random
from contextvars import ContextVar
from collections import Counter
from datetime import date, datetime, time, timedelta, timezone
from statistics import mean
from typing import NamedTuple, Optional, TypedDict

import analysis_constants as constants
import area
import db_connector
import near_term_forecast
import retrieve_complete_forecast as rcf
from json_processor import parse_utc
from background_photo_picker import day_part

clock_format: ContextVar[str] = ContextVar("clock_format", default="24")


class Precipitation(TypedDict):
    name: str
    emoji_active: str
    emoji_inactive: str


@dataclass
class WeatherCondition:
    kind: str
    emoji: str
    text: str
    details: list[dict] = field(default_factory=list)
    symbol: Optional[str] = None
    icon: Optional[str] = None


class CurrentConditions(TypedDict):
    temperature: Optional[int]
    feels_like: Optional[int]
    symbol_code: Optional[str]


class NightForecast(TypedDict):
    avg_temperature: Optional[float]
    symbol_code: Optional[str]
    hourly_temperatures: dict[time, float]


class ForecastReport(TypedDict):
    area_id: int
    area_name: str
    forecast_day: date
    local_now: datetime
    # none when the report is for the next day
    from_hour: Optional[time]
    temperatures: dict
    hourly_temperatures: dict[time, float]
    forecast_checked_at: Optional[datetime]
    uv_index: float
    sunrise_sunset: db_connector.SunriseTimes
    sunny_times: dict[time, float]
    overcast_times: dict[time, float]
    precipitation: Precipitation
    precipitation_high: list[time]
    precipitation_possible: list[time]
    precipitation_window: Optional[float]
    precipitation_window_hours: list[time]
    precipitation_chances: dict[time, float]
    precipitation_amounts: dict[time, float]
    thunder_hours: list[time]
    wind_by_hour: dict[time, db_connector.WindReading]
    right_now: Optional[CurrentConditions]
    night: Optional[NightForecast]
    compared_to_previous_day: Optional[WeatherCondition]


ICON_SUFFIXES = ("_day", "_night", "_polartwilight")


def split_symbol(code: str) -> tuple[str, str]:
    """"fair_night" -> ("fair", "_night"); symbols without a sun variant keep "" """
    for suffix in ICON_SUFFIXES:
        if code.endswith(suffix):
            return code[: -len(suffix)], suffix
    return code, ""


def daylight_minutes(first_hour: int, last_hour: int, sunrise: time, sunset: time) -> int:
    start = datetime.combine(date.min, time(first_hour))
    end = start + timedelta(hours=last_hour - first_hour + 1)
    rise = datetime.combine(date.min, sunrise.replace(tzinfo=None))
    sets = datetime.combine(date.min, sunset.replace(tzinfo=None))
    return max(0, int((min(end, sets) - max(start, rise)).total_seconds() // 60))


def period_symbol(symbols: dict[time, str], hours, tie_hour: int, daylight: int) -> Optional[str]:
    """The period's most common weather, as a day icon if the period has some daylight."""
    seen = [split_symbol(symbols[time(h)]) for h in hours if symbols.get(time(h))]
    if not seen:
        return None
    counts = Counter(base for base, _ in seen)
    top = max(counts.values())
    tied = [base for base in counts if counts[base] == top]
    tie_breaker = split_symbol(symbols[time(tie_hour)])[0] if symbols.get(time(tie_hour)) else None
    base = tie_breaker if tie_breaker in tied else tied[0]

    suffixes = [suffix for b, suffix in seen if b == base and suffix]
    if not suffixes:
        return base
    # minutes
    if daylight >= 30:
        return base + "_day"
    dark = [suffix for suffix in suffixes if suffix != "_day"]
    return base + (Counter(dark).most_common(1)[0][0] if dark else "_night")


class DaylightSunAndWind(NamedTuple):
    minutes: int
    sunny_minutes: int
    calm: bool
    hours: list[time]
    sunny_hours: list[time]


def forecast_steps_by_local_day(area_obj: area.Area) -> tuple[dict, dict]:
    six_hour_steps_by_day = {}
    entries_by_day = {}
    for entry in rcf.latest_full_forecast.get(area_obj.id, []):
        utc_time = parse_utc(entry["forecast_time"])
        local_day = utc_time.astimezone(area_obj.region.timezone).date()
        entries_by_day.setdefault(local_day, []).append(entry)
        if utc_time.hour % 6 == 0 and entry.get("next_6_hours"):
            six_hour_steps_by_day.setdefault(local_day, []).append(entry)
    return six_hour_steps_by_day, entries_by_day


def steps_in_daylight(steps: list[dict], area_obj: area.Area, sunrise: time, sunset: time) -> list[dict]:
    daytime_steps = []
    for step in steps:
        start_hour = parse_utc(step["forecast_time"]).astimezone(area_obj.region.timezone).hour
        if daylight_minutes(start_hour, start_hour + 5, sunrise, sunset) >= 30:
            daytime_steps.append(step)
    return daytime_steps


def most_common_daytime_symbol(steps: list[dict], daytime_steps: list[dict]) -> str:
    counts = Counter(split_symbol(step["next_6_hours"]["symbol_code"])[0] for step in daytime_steps)
    tied = [base for base in counts if counts[base] == max(counts.values())]
    midday_base = split_symbol(steps[2]["next_6_hours"]["symbol_code"])[0]
    return midday_base if midday_base in tied else tied[0]


def steps_with_likely_rain(daytime_steps: list[dict]) -> list[dict]:
    return [
        step for step in daytime_steps
        if (step["next_6_hours"].get("probability_of_precipitation") or 0) >= constants.high_possibility_precipitation
        and (step["next_6_hours"].get("precipitation_amount") or 0) >= constants.push_light_rain_mm
    ]


def precipitation_type_for_steps(steps: list[dict]) -> Precipitation:
    return precipitation_type(
        {step["forecast_time"]: step["air_temperature"] for step in steps},
        {step["forecast_time"]: step["dew_point_temperature"] for step in steps if "dew_point_temperature" in step},
        {step["forecast_time"]: step["next_6_hours"]["probability_of_precipitation"] for step in steps},
    )


def sun_and_wind_in_daylight(entries: list[dict], area_obj: area.Area, sunrise: time, sunset: time) -> DaylightSunAndWind:
    total_minutes = 0
    sunny_minutes = 0
    calm = True
    hours = []
    sunny_hours = []
    for entry in entries:
        start_hour = parse_utc(entry["forecast_time"]).astimezone(area_obj.region.timezone).hour
        hours_covered = 1 if entry.get("next_1_hours") else 6
        minutes = daylight_minutes(start_hour, start_hour + hours_covered - 1, sunrise, sunset)
        if minutes == 0:
            continue
        total_minutes += minutes
        # the hours of this step with at least half an hour of daylight, f.ex 09-12 of a 07-13 block
        light_hours = [
            time(hour) for hour in range(start_hour, min(start_hour + hours_covered, 24))
            if daylight_minutes(hour, hour, sunrise, sunset) >= 30
        ]
        hours += light_hours
        if constants.is_sunny(entry.get("cloud_area_fraction"), entry.get("cloud_area_fraction_low"),
                              entry.get("cloud_area_fraction_medium")):
            sunny_minutes += minutes
            sunny_hours += light_hours
        strength = constants.wind_strength(
            entry.get("wind_speed"), entry.get("wind_speed_of_gust"), entry.get("wind_speed_percentile_90"))
        calm = calm and strength == constants.CALM
    return DaylightSunAndWind(total_minutes, sunny_minutes, calm, hours, sunny_hours)


def is_dry(daytime_steps: list[dict]) -> bool:
    return all(
        (step["next_6_hours"].get("probability_of_precipitation") or 0) < constants.min_precipitation_probability
        for step in daytime_steps
    )


def week_preview(area_obj: area.Area) -> list[dict]:
    six_hour_steps_by_day, entries_by_day = forecast_steps_by_local_day(area_obj)

    week = []
    sun_times = rcf.fetch_sunset_sunrise_for_area(area_obj)
    sunrise, sunset = sun_times["sunrise_time"], sun_times["sunset_time"]
    for days_ahead in range(1, 8):
        day = area_obj.region.today() + timedelta(days=days_ahead)
        steps = six_hour_steps_by_day.get(day, [])
        if len(steps) < 4:
            break
        daytime_steps = steps_in_daylight(steps, area_obj, sunrise, sunset)

        wet_steps = steps_with_likely_rain(daytime_steps)
        precipitation = None
        if wet_steps:
            precipitation = precipitation_type_for_steps(wet_steps)

        daylight = sun_and_wind_in_daylight(entries_by_day[day], area_obj, sunrise, sunset)
        walk = None
        if daytime_steps and is_dry(daytime_steps) and daylight.calm and daylight.sunny_minutes * 2 >= daylight.minutes > 0:
            walk = {"sunny_minutes": daylight.sunny_minutes, "daylight_minutes": daylight.minutes,
                    "hours": daylight.hours, "sunny_hours": daylight.sunny_hours}

        week.append({
            "day": day,
            "avg_temperature": mean(step["air_temperature"] for step in steps),
            "symbol_code": most_common_daytime_symbol(steps, daytime_steps),
            "night_low": steps[0]["next_6_hours"].get("air_temperature_min"),
            "precipitation": precipitation,
            "precipitation_mm": sum(step["next_6_hours"].get("precipitation_amount") or 0 for step in steps),
            "walk": walk,
        })
    return week


def walk_sun_text(walk: dict) -> str:
    if walk["sunny_hours"] == walk["hours"]:
        return "all day"
    return format_hours(bridge_gaps(walk["sunny_hours"], constants.max_bridge_gap_hours))


def days_text(days: list[date], tomorrow: date) -> str:
    names = ["tomorrow" if day == tomorrow else f"{day:%A}" for day in days]
    text = names[-1] if len(names) == 1 else f'{", ".join(names[:-1])} and {names[-1]}'
    return text if days[0] == tomorrow else f"on {text}"


def snow_melt_day(week: list[dict], snow_days: list[date]) -> Optional[date]:
    snow_left = sum(preview["precipitation_mm"] for preview in week if preview["day"] in snow_days)
    for preview in week:
        if preview["day"] > snow_days[-1]:
            snow_left -= max(preview["avg_temperature"], 0) * constants.snow_melt_mm_per_degree_day
            if snow_left <= 0:
                return preview["day"]
    return None


def week_conditions(week: list[dict]) -> list[WeatherCondition]:
    items = []
    days_by_kind = {}
    for preview in week:
        if preview["precipitation"]:
            days_by_kind.setdefault(preview["precipitation"]["name"], []).append(preview["day"])
    for name, days in days_by_kind.items():
        text = f"{name.capitalize()} {days_text(days, week[0]['day'])}"
        melt_day = snow_melt_day(week, days) if name == "snow" else None
        if melt_day:
            text += f", should melt by {melt_day:%A}"
        items.append(WeatherCondition(kind="rain", emoji="", text=text))

    walk_days = [preview for preview in week if preview["walk"]]
    best = None
    for preview in walk_days:
        sun_share = preview["walk"]["sunny_minutes"] / preview["walk"]["daylight_minutes"]
        if best is None or sun_share > best["walk"]["sunny_minutes"] / best["walk"]["daylight_minutes"]:
            best = preview
    if best:
        # up to two days with as many sunny hours: "Thursday or Saturday"
        sunny_hour_count = len(best["walk"]["sunny_hours"])
        same_weather_days = [
            preview for preview in walk_days if len(preview["walk"]["sunny_hours"]) == sunny_hour_count
        ][:2]
        day_name = " or ".join(f'{preview["day"]:%A}' for preview in same_weather_days)
        intros = [
            f"How about a walk on {day_name}?",
            f"Great weather on {day_name}!",
            f"How about a run on {day_name}?",
            f"Perhaps an outdoors day on {day_name}?",
            f"Walk-and-talk on {day_name}?",
            f"Outdoors weather on {day_name}!",
        ]
        # a random phrase seeded with tomorrow's date: the same all day, no fixed order between days
        intro = random.Random(week[0]["day"].toordinal()).choice(intros)
        if len(same_weather_days) == 2:
            text = f"{intro} Sunny, dry, low wind!"
        if len(same_weather_days) == 1:
            text = f"{intro} Sun {walk_sun_text(best['walk'])}, dry, low wind!"
        items.append(WeatherCondition(kind="walk", emoji="", text=text))
    return items


def sky_colours_for_title(local_now: datetime, sunrise: time, sunset: time, symbol_code: Optional[str]) -> str:
    base = split_symbol(symbol_code)[0] if symbol_code else ""
    clear = base in ("clearsky", "fair")
    snow = "snow" in base or "sleet" in base
    rain = "rain" in base and not snow
    part = day_part(local_now.time(), sunrise, sunset)

    minutes_now = local_now.hour * 60 + local_now.minute
    sunrise_minutes = sunrise.hour * 60 + sunrise.minute
    around_sunrise = sunrise_minutes - 30 <= minutes_now < sunrise_minutes + 45

    if part == "night":
        return "night"
    if part != "night" and around_sunrise and clear:
        return "sunrise"
    if part == "sunset" and clear:
        return "sunset"
    if part != "night" and snow:
        return "snow"
    if part != "night" and rain:
        return "rain"
    if part not in ("night", "sunset") and clear and not around_sunrise:
        return "sunny"
    return "cloudy"


def fallback_for_missing_period_data(
    hours: tuple, end_hour: int, hourly_temperatures: dict[time, float]
) -> tuple[Optional[float], tuple]:
    hours_with_data = tuple(hour for hour in range(hours[0], end_hour) if time(hour) in hourly_temperatures)
    if not hours_with_data:
        return None, hours
    return round(mean(hourly_temperatures[time(hour)] for hour in hours_with_data), 1), hours_with_data


def forecast_for_area(area_obj: area.Area, day: str = "today") -> ForecastReport:
    rcf.fetch_forecast_for_area_id(area_obj.id)

    local_now = area_obj.region.now()
    forecast_day = local_now.date() if day == "today" else local_now.date() + timedelta(days=1)

    # analysed values
    avg_temperatures = db_connector.select_related_temperatures(area_obj, forecast_day)
    sunrise_sunset = rcf.fetch_sunset_sunrise_for_area(area_obj)
    symbols = db_connector.hourly_symbols(area_obj, forecast_day)
    hourly_temperatures = db_connector.hourly_temperatures(area_obj, forecast_day)
    hourly_dew_points = db_connector.hourly_temperatures(area_obj, forecast_day, "dew_point_temperature")
    period_ends = {key: until.hour for _, key, until in temperature_periods}
    for key, (hours, tie_hour) in constants.forecast_period_hours.items():
        if avg_temperatures[key]["avg_temperature"] is None:
            average, hours = fallback_for_missing_period_data(hours, period_ends[key], hourly_temperatures)
            avg_temperatures[key]["avg_temperature"] = average
        daylight = daylight_minutes(
            hours[0], hours[-1], sunrise_sunset["sunrise_time"], sunrise_sunset["sunset_time"])
        avg_temperatures[key]["symbol_code"] = period_symbol(symbols, hours, tie_hour, daylight)
    sunny_times, overcast_times = db_connector.evaluate_clouds(
        area_obj,
        forecast_day,
        sunrise_sunset["sunrise_time"],
        sunrise_sunset["sunset_time"],
    )
    precipitation_pct_by_hour = db_connector.hourly_precipitation(
        area_obj, forecast_day, "next_1_hours", "probability_of_precipitation"
    )
    precipitation_amounts = db_connector.hourly_precipitation(
        area_obj, forecast_day, "next_1_hours", "precipitation_amount"
    )
    if day == "today":
        radar = fresh_radar_series(area_obj)
        precipitation_pct_by_hour = with_radar(area_obj, forecast_day, precipitation_pct_by_hour, radar)
        precipitation_amounts = with_radar_amounts(area_obj, forecast_day, precipitation_amounts, radar)
    window_pct_by_hour = db_connector.hourly_precipitation(
        area_obj, forecast_day, "next_6_hours", "probability_of_precipitation"
    )
    uv_index = db_connector.highest_uv_index(area_obj, forecast_day)
    forecast_checked_at = db_connector.latest_forecast_check_at(area_obj)
    wind_by_hour = db_connector.evaluate_wind(area_obj, forecast_day)
    # whole days, before the hours that have passed are cut off
    compared_to_previous_day = compare_with_previous_day(area_obj, forecast_day, avg_temperatures, wind_by_hour)

    from_hour = current_hour_cutoff(local_now, forecast_day)
    sunny_times = from_hour_onwards(sunny_times, from_hour)
    overcast_times = from_hour_onwards(overcast_times, from_hour)
    precipitation_pct_by_hour = from_hour_onwards(precipitation_pct_by_hour, from_hour)
    precipitation_amounts = from_hour_onwards(precipitation_amounts, from_hour)
    window_pct_by_hour = from_hour_onwards(window_pct_by_hour, from_hour)
    wind_by_hour = from_hour_onwards(wind_by_hour, from_hour)
    hourly_temperatures = from_hour_onwards(hourly_temperatures, from_hour)
    hourly_dew_points = from_hour_onwards(hourly_dew_points, from_hour)

    outlook = classify_precipitation(precipitation_pct_by_hour, window_pct_by_hour)
    right_now = None
    if day == "today":
        right_now = right_now_reading(area_obj, from_hour, hourly_temperatures, wind_by_hour)
        daylight = daylight_minutes(
            from_hour.hour, from_hour.hour, sunrise_sunset["sunrise_time"], sunrise_sunset["sunset_time"])
        right_now["symbol_code"] = period_symbol(symbols, [from_hour.hour], from_hour.hour, daylight)

    night_temperatures, night_symbols = {}, {}
    if day == "today" and local_now.hour >= 21:
        next_day = forecast_day + timedelta(days=1)
        night_temperatures = {
            hour: temperature
            for hour, temperature in db_connector.hourly_temperatures(area_obj, next_day).items()
            if hour.hour < 5
        }
        night_symbols = db_connector.hourly_symbols(area_obj, next_day)
    if day == "today" and local_now.hour < 5:
        night_temperatures = {hour: temperature for hour, temperature in hourly_temperatures.items() if hour.hour < 5}
        night_symbols = symbols

    night = None
    averaged_hours = [hour.hour for hour in sorted(night_temperatures)]
    if averaged_hours:
        night = NightForecast(
            avg_temperature=round(mean(night_temperatures[time(hour)] for hour in averaged_hours), 1),
            symbol_code=period_symbol(night_symbols, averaged_hours, 3, 0),
            hourly_temperatures=night_temperatures,
        )

    return ForecastReport(
        area_id=area_obj.id,
        area_name=area_obj.display_name,
        forecast_day=forecast_day,
        local_now=local_now,
        from_hour=from_hour,
        temperatures=avg_temperatures,
        hourly_temperatures=hourly_temperatures,
        uv_index=uv_index,
        forecast_checked_at=forecast_checked_at,
        sunrise_sunset=sunrise_sunset,
        sunny_times=sunny_times,
        overcast_times=overcast_times,
        precipitation=precipitation_type(hourly_temperatures, hourly_dew_points, precipitation_pct_by_hour),
        precipitation_high=outlook.high,
        precipitation_possible=outlook.possible,
        precipitation_window=outlook.window_probability,
        precipitation_window_hours=outlook.window_hours,
        precipitation_chances=precipitation_pct_by_hour,
        precipitation_amounts=precipitation_amounts,
        thunder_hours=[hour for hour, code in symbols.items() if code and "thunder" in code],
        wind_by_hour=wind_by_hour,
        right_now=right_now,
        night=night,
        compared_to_previous_day=compared_to_previous_day,
    )


_past_day_readings: dict[date, dict[int, tuple[dict, dict]]] = {}  # past date -> area id -> temperatures, wind


def readings_for_past_day(area_obj: area.Area, past_day: date) -> tuple[dict, dict]:
    if past_day not in _past_day_readings:
        _past_day_readings.clear()
        _past_day_readings[past_day] = {}
    if area_obj.id not in _past_day_readings[past_day]:
        _past_day_readings[past_day][area_obj.id] = (
            db_connector.select_related_temperatures(area_obj, past_day),
            db_connector.evaluate_wind(area_obj, past_day),
        )
    return _past_day_readings[past_day][area_obj.id]


def compare_with_previous_day(
    area_obj: area.Area, forecast_day: date, temperatures: dict, wind_by_hour: dict[time, db_connector.WindReading]
) -> Optional[WeatherCondition]:
    previous_day = forecast_day - timedelta(days=1)
    previous_name = "yesterday" if forecast_day == area_obj.region.today() else "today"

    if previous_day < area_obj.region.today():
        previous_temperatures, previous_wind = readings_for_past_day(area_obj, previous_day)
    else:
        previous_temperatures = db_connector.select_related_temperatures(area_obj, previous_day)
        previous_wind = db_connector.evaluate_wind(area_obj, previous_day)
    shared_periods = [
        key for key in previous_temperatures
        if previous_temperatures[key]["avg_temperature"] is not None
        and temperatures.get(key, {}).get("avg_temperature") is not None
    ]
    temperature_change = 0
    if shared_periods:
        temperature_change = round_temperature(
            mean(float(temperatures[key]["avg_temperature"]) for key in shared_periods)
            - mean(float(previous_temperatures[key]["avg_temperature"]) for key in shared_periods)
        )

    tile_hours = []
    for hours, _ in constants.forecast_period_hours.values():
        tile_hours += [time(hour) for hour in hours]
    shared_hours = [hour for hour in tile_hours if hour in wind_by_hour and hour in previous_wind]
    much_windier = False
    if shared_hours:
        wind = mean(
            constants.static_wind_speed(wind_by_hour[hour].speed, wind_by_hour[hour].percentile_90) or 0.0
            for hour in shared_hours
        )
        previous_wind_average = mean(
            constants.static_wind_speed(previous_wind[hour].speed, previous_wind[hour].percentile_90) or 0.0
            for hour in shared_hours
        )
        much_windier = (wind >= constants.moderate_wind_speed
                        and wind - previous_wind_average >= constants.min_shown_wind_increase)

    temperature_text = None
    if abs(temperature_change) >= constants.min_shown_temperature_change:
        temperature_text = f"{abs(temperature_change)}° {'colder' if temperature_change < 0 else 'warmer'}"

    if temperature_text and much_windier:
        return WeatherCondition(kind="change", emoji="🌡️", text=f"{temperature_text} and windier than {previous_name}")
    if temperature_text and not much_windier:
        return WeatherCondition(kind="change", emoji="🌡️", text=f"{temperature_text} than {previous_name}")
    if not temperature_text and much_windier:
        return WeatherCondition(kind="change", emoji="💨", text=f"Windier than {previous_name}")
    return None


def right_now_reading(area_obj: area.Area, hour: time, hourly_temperatures: dict, wind_by_hour: dict) -> CurrentConditions:
    right_now = CurrentConditions(temperature=None, feels_like=None, symbol_code=None)
    temperature = hourly_temperatures.get(hour)
    if temperature is not None:
        temperature = float(temperature)
        right_now["temperature"] = round_temperature(temperature)
        reading = wind_by_hour.get(hour)
        wind_kmh = float(reading.speed) * 3.6 if reading and reading.speed is not None else 0.0
        # wind chill formula: to be adjusted
        if temperature <= 10 and wind_kmh >= 4.8:
            wind_factor = wind_kmh ** 0.16
            feels_like = 13.12 + 0.6215 * temperature - 11.37 * wind_factor + 0.3965 * temperature * wind_factor
            if abs(round_temperature(feels_like) - round_temperature(temperature)) >= 2:
                right_now["feels_like"] = round_temperature(feels_like)
    return right_now


def fresh_radar_series(area_obj: area.Area) -> Optional[near_term_forecast.NearTermSeries]:
    if not near_term_forecast.is_covered(area_obj):
        return None
    series = near_term_forecast.latest_series(area_obj)
    if series is None or not near_term_forecast.is_fresh(series, datetime.now(timezone.utc)):
        return None
    return series


def with_radar_amounts(
    area_obj: area.Area,
    forecast_day: date,
    amounts: dict[time, float],
    series: Optional[near_term_forecast.NearTermSeries],
) -> dict[time, float]:
    if series is None:
        return amounts

    tz = area_obj.region.timezone
    radar_amounts = {
        moment.astimezone(tz).time(): rate
        for moment, rate in near_term_forecast.average_rain_per_hour(series).items()
        if moment.astimezone(tz).date() == forecast_day
    }
    return {**amounts, **radar_amounts}


def with_radar(
    area_obj: area.Area,
    forecast_day: date,
    hourly: dict[time, float],
    series: Optional[near_term_forecast.NearTermSeries],
) -> dict[time, float]:
    if series is None:
        return hourly

    tz = area_obj.region.timezone
    by_moment = {datetime.combine(forecast_day, hour, tzinfo=tz): p for hour, p in hourly.items()}
    adjusted = near_term_forecast.apply_radar(by_moment, near_term_forecast.radar_hours(series))
    return {
        moment.astimezone(tz).time(): probability
        for moment, probability in sorted(adjusted.items())
        if moment.astimezone(tz).date() == forecast_day
    }


class PrecipitationOutlook(NamedTuple):
    high: list[time]
    possible: list[time]
    # the two below are set instead of the hour lists when the timing is unresolved
    window_probability: Optional[float]
    window_hours: list[time]


# each next_6_hours value is the chance of rain in the six hours from its hour
WINDOW_HOURS = 6


def classify_precipitation(hourly: dict, window: dict) -> PrecipitationOutlook:
    named = {
        hour: probability
        for hour, probability in hourly.items()
        if probability >= constants.min_precipitation_probability
    }
    if max(named.values(), default=0) >= constants.confident_hour_probability:
        high = [
            hour
            for hour, probability in named.items()
            if probability > constants.high_possibility_precipitation
        ]
        possible = [hour for hour in named if hour not in high]
        return PrecipitationOutlook(high, possible, None, [])

    # fix the overlap with next day
    in_day = {
        hour: probability
        for hour, probability in window.items()
        if hour.hour <= 24 - WINDOW_HOURS
    }
    if max(in_day.values(), default=0) < constants.min_precipitation_probability:
        return PrecipitationOutlook([], [], None, [])
    peak_start = max(in_day, key=in_day.get)

    span = [
        hour
        for hour, probability in hourly.items()
        if probability >= constants.possible_hour_probability
    ]
    if not span:
        # the chance is too low, state the window
        span = [time(h) for h in range(peak_start.hour, peak_start.hour + WINDOW_HOURS)]
    return PrecipitationOutlook([], [], in_day[peak_start], sorted(span))


def format_forecast_text(report: ForecastReport, greeting: Optional[str] = None) -> str:
    # Day of week name, numeric day of month, month name
    day_text = report["forecast_day"].strftime('%A %-d %B')
    if greeting is None:
        greeting = get_greeting(report["local_now"].hour)

    return f"""
{greeting}

Forecast for {day_text}, {report["area_name"]}:

{compose_temperature_text(report["temperatures"], report["from_hour"])}

{compose_conditions_text(report)}
"""


def conditions(
    report: ForecastReport, min_moderate_run_hours: int = 1, min_moderate_total_hours: int = 1
) -> list["WeatherCondition"]:
    sunset = report["sunrise_sunset"]["sunset_time"].replace(tzinfo=None)
    today_after_sunset = report["from_hour"] is not None and report["local_now"].time() >= sunset
    items = [report["compared_to_previous_day"]] if report["compared_to_previous_day"] else []
    items += [] if today_after_sunset else sunny_conditions(report["sunny_times"], report["from_hour"])
    items += precipitation_conditions(
        report["precipitation_high"], report["precipitation_possible"],
        report["precipitation_window"], report["precipitation_window_hours"],
        report["precipitation"], report["precipitation_amounts"], report["from_hour"],
        report["thunder_hours"],
    )
    items += wind_conditions(
        report["wind_by_hour"], min_moderate_run_hours, min_moderate_total_hours, report["from_hour"])
    uv_index = report["uv_index"]
    if uv_index is not None and float(uv_index) >= constants.min_shown_uv_index:
        items.append(WeatherCondition(
            kind="uv", emoji="🔸",
            text=f'Max UV index: {int(float(uv_index) + 0.5)}',
        ))
    return items


def compose_conditions_text(report: ForecastReport) -> str:
    return "\n".join(f'{item.emoji} {item.text}' for item in conditions(report))


def format_forecast_text_short(report: ForecastReport, alerts=()) -> str:
    """For push notification messages to be readable"""
    temps = report["temperatures"]
    temp_part = "/".join(
        compact_temperature(temps.get(key, {}).get("avg_temperature"))
        for _, key, _ in temperature_periods
    )

    parts = [temp_part, compact_precipitation_text(report)]

    colour_emoji = {"red": "🔴", "orange": "🟠", "yellow": "🟡"}
    shown_alerts = [alert for alert in alerts if alert.color in colour_emoji]
    shown_alerts.sort(key=lambda alert: list(colour_emoji).index(alert.color))
    if shown_alerts:
        parts.append(" ".join(dict.fromkeys(
            f"{colour_emoji[alert.color]} {alert.name.lower()} alert" for alert in shown_alerts
        )))

    if report["sunny_times"]:
        sunny_hours = bridge_gaps(sorted(report["sunny_times"]), constants.max_bridge_gap_hours)
        parts.append(f"🌞 {format_hours(sunny_hours, in_sentence=False)}")

    windy_hours = sorted({
        hour for hour, reading in report["wind_by_hour"].items()
        if constants.wind_strength(reading.speed, reading.gust, reading.percentile_90)
        in (constants.MODERATE, constants.STRONG)
    })
    if windy_hours:
        windy_hours = bridge_gaps(windy_hours, constants.max_bridge_gap_hours)
        parts.append(f"💨 {format_hours(windy_hours, in_sentence=False)}")

    # two parts per line keeps the push short
    lines = [" ".join(parts[start:start + 2]) for start in range(0, len(parts), 2)]
    return "\n".join(lines)


def round_temperature(value) -> int:
    return math.floor(float(value) + 0.5)


def compact_temperature(value: Optional[float]) -> str:
    return "–" if value is None else f"{round_temperature(value)}°"


def compact_precipitation_text(report: ForecastReport) -> str:
    precipitation = report["precipitation"]
    hours = sorted(set(report["precipitation_high"]) | set(report["precipitation_possible"]))
    if hours:
        hours = bridge_gaps(hours, constants.max_bridge_gap_hours)
        # removing faint hours from push to not mislead users
        if precipitation["name"] in ("snow", "sleet"):
            min_push_mm = constants.rain_starting_rate
        else:
            min_push_mm = constants.push_light_rain_mm
        faint_hours = {
            hour for hour in hours
            if report["precipitation_amounts"].get(hour, 0.0) < min_push_mm
            or report["precipitation_chances"].get(hour, 0.0) < constants.high_possibility_precipitation
        }
        kept_hours = []
        for interval in split_into_intervals(hours):
            while interval and interval[0] in faint_hours:
                interval = interval[1:]
            while interval and interval[-1] in faint_hours:
                interval = interval[:-1]
            kept_hours += interval
        if kept_hours:
            heaviest = max(report["precipitation_amounts"].get(hour, 0.0) for hour in kept_hours)
            _, label = precipitation_level(heaviest, precipitation["name"])
            return f'{precipitation["emoji_active"]} {label.lower()} {format_hours(kept_hours)}'
        return f'{precipitation["emoji_active"]} light {precipitation["name"]} {format_hours(hours)}'
    if report["precipitation_window_hours"]:
        window_hours = bridge_gaps(report["precipitation_window_hours"], constants.max_bridge_gap_hours)
        return (f'{precipitation["emoji_active"]} might {precipitation["name"]} '
                f'{format_hours(window_hours)}')
    dry_name = "rain" if precipitation["name"] == "sleet" else precipitation["name"]
    return f'{precipitation["emoji_inactive"]} no {dry_name}'


def morning_forecast(user_id):
    area_id = db_connector.fetch_user_location(user_id)
    area_obj = area.areas.get(area_id, area.areas[constants.default_area_id])
    return format_forecast_text(forecast_for_area(area_obj))

# boundaries of when period is shown in the forecast
temperature_periods = (
    ("Morning", "morning", time(12)),
    ("Afternoon", "midday", time(18)),
    ("Evening", "evening", time(23)),
)

def compose_temperature_text(avg_temperatures: dict, cutoff: Optional[time]) -> str:
    return "\n".join(
        f"{label}: {format_temperature(avg_temperatures[key]['avg_temperature'])}"
        for label, key, until in temperature_periods
        if cutoff is None or until > cutoff
    )


def current_hour_cutoff(local_now: datetime, forecast_day) -> Optional[time]:
    if forecast_day != local_now.date():
        return None
    return local_now.time().replace(minute=0, second=0, microsecond=0)


def from_hour_onwards(by_hour: dict, cutoff: Optional[time]) -> dict:
    if cutoff is None:
        return by_hour
    return {hour: value for hour, value in by_hour.items() if hour >= cutoff}


def wind_from_degrees(hours, wind_by_hour: dict) -> Optional[float]:
    east, north, total_speed = 0.0, 0.0, 0.0
    for hour in hours:
        reading = wind_by_hour.get(hour)
        if reading is None or reading.speed is None or reading.direction is None:
            continue
        speed = float(reading.speed)
        angle = math.radians(float(reading.direction))
        east += speed * math.sin(angle)
        north += speed * math.cos(angle)
        total_speed += speed

    if total_speed == 0 or math.hypot(east, north) < total_speed / 2:
        return None
    return math.degrees(math.atan2(east, north)) % 360


def wind_arrow(hours, wind_by_hour: dict) -> str:
    from_degrees = wind_from_degrees(hours, wind_by_hour)
    if from_degrees is None:
        return ""
    return ("↓", "↙", "←", "↖", "↑", "↗", "→", "↘")[round(from_degrees / 45) % 8]


def wind_hours_with_arrows(hours, windy_hours: frozenset, wind_by_hour: dict, current_hour: Optional[time]) -> str:
    compass_by_arrow = {"↓": {"N"}, "↙": {"N", "E"}, "←": {"E"}, "↖": {"S", "E"},
                        "↑": {"S"}, "↗": {"S", "W"}, "→": {"W"}, "↘": {"N", "W"}}
    texts = []
    for interval in split_into_intervals(hours):
        stretches = split_into_intervals([hour for hour in interval if hour in windy_hours])
        arrows = [wind_arrow(stretch, wind_by_hour) for stretch in stretches]
        shared = set.intersection(*(compass_by_arrow[arrow] for arrow in arrows)) if arrows and all(arrows) else set()
        shared_arrow = next((arrow for arrow, compass in compass_by_arrow.items() if compass == shared), "")
        no_direction_anywhere = not any(arrows)
        pieces = [(shared_arrow, interval)] if shared_arrow or no_direction_anywhere else list(zip(arrows, stretches))
        for arrow, piece in pieces:
            times = format_hours(piece, current_hour)
            texts.append(f"{arrow} {times}" if arrow else times)
    return ", ".join(texts)


def wind_conditions(
    wind_by_hour: dict, min_moderate_run_hours: int = 1, min_moderate_total_hours: int = 1,
    current_hour: Optional[time] = None,
) -> list["WeatherCondition"]:
    strong, moderate = [], []
    for hour, reading in sorted(wind_by_hour.items()):
        strength = constants.wind_strength(
            reading.speed, reading.gust, reading.percentile_90
        )
        if strength == constants.STRONG:
            strong.append(hour)
        elif strength == constants.MODERATE:
            moderate.append(hour)

    strong_set, moderate_set = frozenset(strong), frozenset(moderate)

    items = []
    if strong:
        strong = bridge_gaps(strong, constants.max_bridge_gap_hours, blocked=moderate_set)
        items.append(WeatherCondition(kind="wind", emoji="\U0001f32c\ufe0f",
                               text=f"Strong wind {wind_hours_with_arrows(strong, strong_set, wind_by_hour, current_hour)}"))

    moderate = [hour for hour in moderate if hour >= constants.moderate_wind_mentioned_from]
    bridged_moderate = bridge_gaps(moderate, constants.max_bridge_gap_hours, blocked=strong_set)
    shown_moderate = [hour for interval in split_into_intervals(bridged_moderate) if len(interval) >= 2 for hour in interval]
    has_long_enough_run = any(len(run) >= min_moderate_run_hours for run in split_into_intervals(moderate))
    enough_hrs_total = len(moderate) >= min_moderate_total_hours
    if shown_moderate and has_long_enough_run and enough_hrs_total:
        items.append(WeatherCondition(kind="wind", emoji="\U0001f4a8",
                               text=f"Moderate wind {wind_hours_with_arrows(shown_moderate, moderate_set, wind_by_hour, current_hour)}"))

    if items:
        groups = []
        for hour, reading in sorted(wind_by_hour.items()):
            if reading.speed is None or (current_hour is not None and hour < current_hour):
                continue
            together = (groups[-1] if groups else []) + [hour]
            speeds = [round(float(wind_by_hour[h].speed)) for h in together]
            gusts = [round(float(wind_by_hour[h].gust)) for h in together if wind_by_hour[h].gust is not None]
            if groups and max(speeds) - min(speeds) <= 1 and (not gusts or max(gusts) - min(gusts) <= 1):
                groups[-1].append(hour)
            else:
                groups.append([hour])

        strength_order = [constants.CALM, constants.MODERATE, constants.STRONG]
        for hours in groups:
            readings = [wind_by_hour[hour] for hour in hours]
            speeds = [float(reading.speed) for reading in readings]
            gusts = [float(reading.gust) for reading in readings if reading.gust is not None]
            from_degrees = wind_from_degrees(hours, wind_by_hour)
            items[-1].details.append({
                "hours": format_hours(hours, in_sentence=False),
                "degrees": None if from_degrees is None else round(from_degrees),
                "speed": round(sum(speeds) / len(speeds)),
                "gust": round(max(gusts)) if gusts else None,
                "strength": max((constants.wind_strength(reading.speed, reading.gust, reading.percentile_90)
                                 for reading in readings), key=strength_order.index),
            })
    return items


def compose_wind_text(wind_by_hour: dict) -> str:
    return "\n".join(
        f'{item.emoji} {item.text}' for item in wind_conditions(wind_by_hour)
    )


def split_into_intervals(hours) -> list:
    intervals = []
    for hour in hours:
        if intervals and hour.hour == intervals[-1][-1].hour + 1:
            intervals[-1].append(hour)
        else:
            intervals.append([hour])
    return intervals


def bridge_gaps(hours, max_gap_hours: int, blocked=frozenset()) -> list:
    # fill gaps of at most max_gap_hours between intervals f.ex [7, 8, 10] -> [7, 8, 9, 10]
    intervals = split_into_intervals(hours)
    if len(intervals) <= 1:
        return hours

    merged = list(intervals[0])
    for interval in intervals[1:]:
        gap_start, gap_end = merged[-1].hour + 1, interval[0].hour
        gap_hours = [time(h) for h in range(gap_start, gap_end)]
        if gap_hours and len(gap_hours) <= max_gap_hours and not any(h in blocked for h in gap_hours):
            merged.extend(gap_hours)
        merged.extend(interval)
    return merged


def format_hours(hours, current_hour: Optional[time] = None, in_sentence: bool = True) -> str:
    twelve_hour = clock_format.get() == "12"
    texts = []
    for interval in split_into_intervals(hours):
        start, end = interval[0], interval[-1]
        starts_now = start == current_hour
        same_half_of_day = start.strftime("%p") == end.strftime("%p")
        if starts_now and len(interval) == 1:
            texts.append("now")
        elif starts_now and len(interval) > 1:
            texts.append(f"until {format_hour(end)}")
        elif len(interval) == 1 and in_sentence:
            texts.append(f"at {format_hour(start)}")
        elif len(interval) == 1 and not in_sentence:
            texts.append(format_hour(start))
        elif twelve_hour and same_half_of_day:
            texts.append(f"{start.strftime('%I').lstrip('0')}–{format_hour(end)}")
        elif twelve_hour and not same_half_of_day:
            texts.append(f"{format_hour(start)}–{format_hour(end)}")
        else:
            texts.append(f"{format_hour(start)}–{format_hour(end)}")
    return ", ".join(texts)


def hours_without_rain(rainy_hours, from_hour: Optional[time]) -> list:
    first_hour = from_hour.hour if from_hour else 0
    return [time(hour) for hour in range(first_hour, 24) if time(hour) not in rainy_hours]


def format_hour(moment) -> str:
    twelve_hour = clock_format.get() == "12"
    if twelve_hour and moment.minute == 0:
        return moment.strftime("%I %p").lstrip("0")
    if twelve_hour and moment.minute != 0:
        return moment.strftime("%I:%M %p").lstrip("0")
    if moment.minute == 0:
        return moment.strftime("%H")
    return moment.strftime("%H:%M")

def format_temperature(value) -> str:
    return "no data" if value is None else f"{value} °C"

def precipitation_level(amount: float, name: str) -> tuple[str, str]:
    icon_name = name if name in ("snow", "sleet") else "rain"
    if amount >= constants.heavy_rain_rate:
        return f"heavy{icon_name}", f"Heavy {name}"
    if constants.moderate_rain_rate <= amount < constants.heavy_rain_rate:
        return icon_name, name.capitalize()
    if constants.rain_starting_rate <= amount < constants.moderate_rain_rate:
        return f"light{icon_name}", f"Light {name}"
    if amount < constants.rain_starting_rate:
        return f"light{icon_name}", "Drizzle" if name == "rain" else f"Very light {name}"


def precipitation_symbol(hours, amounts: dict, thunder_hours, name: str) -> str:
    heaviest = max((amounts.get(hour, 0.0) for hour in hours), default=0.0)
    symbol, _ = precipitation_level(heaviest, name)
    if any(hour in thunder_hours for hour in hours):
        symbol += "andthunder"
    return symbol


def precipitation_conditions(
    highprcpt, potentialprcpt, window_probability, window_hours, precipitation, amounts, from_hour=None,
    thunder_hours=(),
) -> list["WeatherCondition"]:
    name = precipitation["name"]
    active, inactive = precipitation["emoji_active"], precipitation["emoji_inactive"]

    rainy_hours = set(highprcpt) | set(potentialprcpt)

    stretches = []
    for hour in sorted(rainy_hours):
        level = precipitation_level(amounts.get(hour, 0.0), name)
        continues_stretch = (
            stretches and stretches[-1]["level"] == level
            and stretches[-1]["hours"][-1].hour + 1 == hour.hour
        )
        if continues_stretch:
            stretches[-1]["hours"].append(hour)
        else:
            stretches.append({"level": level, "hours": [hour]})

    details = []
    for stretch in stretches:
        symbol, label = stretch["level"]
        average_mm = mean(amounts.get(hour, 0.0) for hour in stretch["hours"])
        amount = f"{average_mm:.1f} mm/h" if average_mm >= 0.05 else "<0.1 mm/h"
        details.append({
            "symbol": symbol, "label": label, "hours": format_hours(stretch["hours"], from_hour, in_sentence=False),
            "amount": amount,
        })
    dry = hours_without_rain(rainy_hours, from_hour)
    mostly_rainy = len(rainy_hours) >= len(dry) and len(rainy_hours) >= constants.min_mostly_rainy_hours
    dry_then_rain_to_the_end = len(dry) > 0 and len(rainy_hours) > 0 and max(dry) < min(rainy_hours)
    if mostly_rainy and not dry_then_rain_to_the_end:
        heaviest = max(amounts.get(hour, 0.0) for hour in rainy_hours)
        intensity = f"Light {name}" if heaviest < constants.moderate_rain_rate else name.capitalize()
        if len(dry) >= 2:
            text = f"{intensity} most of the day"
        elif from_hour:
            text = f"{intensity} for the rest of the day"
        else:
            text = f"{intensity} all day"
        return [WeatherCondition(kind="rain", emoji=active, text=text, details=details,
                                 symbol=precipitation_symbol(rainy_hours, amounts, thunder_hours, name))]

    merged_likely, merged_possible = [], []
    for interval in split_into_intervals(sorted(rainy_hours)):
        if any(hour in highprcpt for hour in interval):
            merged_likely += interval
        else:
            merged_possible += interval
    high_set, possible_set = frozenset(merged_likely), frozenset(merged_possible)

    items = []
    if merged_likely:
        high = bridge_gaps(merged_likely, constants.max_bridge_gap_hours, blocked=possible_set)
        heaviest = max(amounts.get(hour, 0.0) for hour in high)
        _, label = precipitation_level(heaviest, name)
        items.append(WeatherCondition(
            kind="rain", emoji=active,
            text=f"{label} {format_hours(high, from_hour)}",
            symbol=precipitation_symbol(high, amounts, thunder_hours, name)))
    if merged_possible:
        possible = bridge_gaps(merged_possible, constants.max_bridge_gap_hours, blocked=high_set)
        items.append(WeatherCondition(
            kind="rain", emoji=active,
            text=f"Might {name} {format_hours(possible, from_hour)}",
            symbol=precipitation_symbol(possible, amounts, thunder_hours, name)))
    if items:
        items[0].details = details
        return items

    if window_probability is None:
        dry_name = "rain" if name == "sleet" else name
        return [WeatherCondition(kind="rain", emoji=inactive, text=f"No {dry_name} in sight!")]

    window_hours = bridge_gaps(window_hours, constants.max_bridge_gap_hours)
    span = f" {format_hours(window_hours, from_hour)}" if window_hours else ""
    return [WeatherCondition(
        kind="rain", emoji=active,
        text=f"Potential for {name}{span} ({round(window_probability)}% chance)",
        symbol=precipitation_symbol(window_hours, amounts, thunder_hours, name))]


def compose_precipitation_text(
    highprcpt, potentialprcpt, window_probability, window_hours, precipitation
) -> str:
    return "\n".join(
        f'{item.emoji} {item.text}'
        for item in precipitation_conditions(
            highprcpt, potentialprcpt, window_probability, window_hours, precipitation, {}
        )
    )


def get_greeting(current_hour: int):
    # Define the time ranges and their respective greeting phrases
    greetings = [
        (
            (5, 12),
            ["Goood morning! 🐦", "Good morning! ☀🐓", "Labrīt!", "Coffee, tea, yerba mate..."],
        ),
        (
            (12, 18),
            [
                "Good afternoon!",
                "Has your day been good to you so far?",
                "Enjoying the weather?",
                "Well hello there!",
            ],
        ),
        (
            (18, 23),
            [
                "Good evening 🌆",
                "Looking good over there 😎",
                "Glad to see you again!",
                "Ciao!",
                "Greetings, human!",
            ],
        ),
        (
            (23, 5),
            [
                "Shouldn't you be asleep? 🤨",
                "😪",
                "🦉",
                "Still up?",
                "It's way past <b>my</b> bedtime!",
                "It's a bit late, but sure...",
            ],
        ),
    ]

    # Find the matching greeting range and choose a random greeting
    for (start, end), phrases in greetings:
        if start <= current_hour < end or (
            start > end and (current_hour >= start or current_hour < end)
        ):
            return random.choice(phrases)


def detect_sun_change(user_id):
    int_location = db_connector.fetch_user_location(user_id)
    return detect_sun_change_for_area(area.areas[int_location])


def detect_sun_change_for_area(select_area: area.Area):
    local_now = select_area.region.now()
    # the morning push is built from the last run before the last early push, as for rain alerts
    last_early_push = max(
        at for at in constants.morning_push_times if at.hour < constants.quiet_hours_end
    )
    pushed_at = datetime.combine(local_now.date(), last_early_push, tzinfo=local_now.tzinfo)
    if local_now < pushed_at:
        log.debug('No morning push to compare with yet')
        return None

    rcf.fetch_forecast_for_area_id(select_area.id)
    sun_times = rcf.fetch_sunset_sunrise_for_area(select_area)
    sunset = datetime.combine(local_now.date(), sun_times["sunset_time"], tzinfo=local_now.tzinfo)
    pushed_forecast = db_connector.select_forecast_run(select_area, pushed_at, sunset)
    latest_forecast = db_connector.select_forecast_run(select_area, local_now, sunset)

    if not pushed_forecast or not latest_forecast:
        log.info('Not enough stored forecasts to compare yet')
        return None

    pushed_forecast_at = pushed_forecast[0]['created_at']
    latest_forecast_at = latest_forecast[0]['created_at']
    log.info(f"morning push forecast at: {pushed_forecast_at}, last at {latest_forecast_at}")

    if pushed_forecast_at == latest_forecast_at:
        log.debug('No changes to analyse yet')
        return None

    latest_run_hour = datetime.fromisoformat(latest_forecast_at).replace(minute=0, second=0)
    now_sunny_at = compare_two_forecasts(
        group_by_time(pushed_forecast), group_by_time(latest_forecast),
        latest_run_hour, sun_times["sunrise_time"], sun_times["sunset_time"],
    )
    if not now_sunny_at:
        log.info('No hours turned sunny between the two forecasts')
        return None

    hours = format_hours(sorted(moment.time() for moment in now_sunny_at), in_sentence=False)
    return f"Sunnier than this morning's forecast: {hours}"


def compare_two_forecasts(
    g_previous_forecast: dict, g_current_forecast: dict, from_hour: datetime, sunrise: time, sunset: time
) -> list:
    now_sunny_at = []
    for timet in set(g_previous_forecast.keys()).union(g_current_forecast.keys()):
        json_previous = g_previous_forecast.get(timet)
        json_latest = g_current_forecast.get(timet)

        if not (json_previous and json_latest):
            log.debug(
                f"Time {timet} only present in "
                f"{'the earlier' if json_previous else 'the later'} forecast"
            )
            continue

        datetimet = datetime.fromisoformat(timet)
        if datetimet < from_hour:
            continue
        if daylight_minutes(datetimet.hour, datetimet.hour, sunrise, sunset) < 30:
            continue

        total_clouds = json_latest.get('cloud_area_fraction')
        definitely_sunny = total_clouds is not None and float(total_clouds) < constants.max_total_clouds
        if not calculate_if_sunny(json_previous) and definitely_sunny:
            log.info(f'Cloud change detected at {timet}')
            now_sunny_at.append(datetimet)

    return now_sunny_at


def sunny_conditions(sunny_times: dict[time, float], current_hour: Optional[time] = None) -> list["WeatherCondition"]:
    if not sunny_times:
        return [WeatherCondition(kind="sun", emoji="😔", text="No sunny times")]
    hours = bridge_gaps(sorted(sunny_times), constants.max_bridge_gap_hours)
    return [WeatherCondition(
        kind="sun", emoji="🌞",
        text=f"Expect sun {format_hours(hours, current_hour)}",
    )]


def compose_sunny_text(sunny_times: dict[time, float]) -> str:
    return "\n".join(
        f'{item.emoji} {item.text}' for item in sunny_conditions(sunny_times)
    )


def calculate_if_sunny(json_data) -> bool:
    return constants.is_sunny(
        json_data.get('cloud_area_fraction'),
        json_data.get('cloud_area_fraction_low'),
        json_data.get('cloud_area_fraction_medium'),
    )

def wet_bulb_temperature(temperature: float, dew_point: float) -> float:
    # humidity from the dew point (Magnus formula) and Stull's 2011 wet-bulb formula
    humidity = 100 * math.exp(17.625 * dew_point / (243.04 + dew_point)) / math.exp(17.625 * temperature / (243.04 + temperature))
    return (
        temperature * math.atan(0.151977 * math.sqrt(humidity + 8.313659))
        + math.atan(temperature + humidity)
        - math.atan(humidity - 1.676331)
        + 0.00391838 * humidity ** 1.5 * math.atan(0.023101 * humidity)
        - 4.686035
    )


def precipitation_kind(wet_bulb: float) -> str:
    if wet_bulb < constants.max_snow_wet_bulb:
        return "snow"
    if constants.max_snow_wet_bulb <= wet_bulb <= constants.max_sleet_wet_bulb:
        return "sleet"
    return "rain"


def precipitation_kind_next_hours(area_obj: area.Area) -> str:
    local_now = area_obj.region.now()
    today = local_now.date()
    temperatures = db_connector.hourly_temperatures(area_obj, today)
    dew_points = db_connector.hourly_temperatures(area_obj, today, "dew_point_temperature")
    hours = [time(local_now.hour), time((local_now.hour + 1) % 24)]
    wet_bulbs = [
        wet_bulb_temperature(float(temperatures[hour]), float(dew_points[hour]))
        for hour in hours if hour in temperatures and hour in dew_points
    ]
    return precipitation_kind(mean(wet_bulbs)) if wet_bulbs else "precipitation"


def precipitation_type(
    temperatures: dict[time, float], dew_points: dict[time, float], chances: dict[time, float]
) -> Precipitation:
    precipitation_by_kind = {
        "rain": {"name": "rain", "emoji_active": "🌧️", "emoji_inactive": "🌂"},
        "sleet": {"name": "sleet", "emoji_active": "🌨️", "emoji_inactive": "🌂"},
        "snow": {"name": "snow", "emoji_active": "☃️", "emoji_inactive": "🐻‍❄️"},
    }
    wet_bulbs = {
        hour: wet_bulb_temperature(float(temperatures[hour]), float(dew_points[hour]))
        for hour in temperatures if hour in dew_points
    }
    wet_hour_kinds = [
        precipitation_kind(wet_bulb) for hour, wet_bulb in wet_bulbs.items()
        if chances.get(hour, 0) >= constants.min_precipitation_probability
    ]
    if wet_hour_kinds:
        return precipitation_by_kind[Counter(wet_hour_kinds).most_common(1)[0][0]]
    if wet_bulbs:
        return precipitation_by_kind[precipitation_kind(mean(wet_bulbs.values()))]
    return {"name": "precipitation", "emoji_active": "🌧️", "emoji_inactive": "🌂"}


def group_by_time(data):
    return {item['forecast_time']: item['data'] for item in data}

def assign_user_location(user_id, area: area.Area):
    db_connector.update_user_location(user_id, area)

def fetch_user_location(user_id) -> str:
    area_int = db_connector.fetch_user_location(user_id)
    return area.areas[area_int].display_name

def toggle_updates(user_id) -> bool:
    return db_connector.toggle_updates(user_id)

