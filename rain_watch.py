"""Watch the radar for rain the morning forecast did not promise."""
import asyncio
import logging
from datetime import datetime, timedelta
from typing import NamedTuple, Optional

from telegram import Bot

import analysis_constants as constants
import app_config
import area
import assistant
import db_connector as db
import near_term_forecast
import scheduler
import web_push

log = logging.getLogger(__name__)

TEST_USERS = app_config.users["test-users"]

# Heavy enough to matter no matter what the morning forecast was
HEAVY = "heavy"
# Rain the morning forecast did not call for
UNFORESEEN = "unforeseen"


class RainAlert(NamedTuple):
    kind: str
    starts_at: datetime  # UTC
    peak_rate: float  # mm/h
    minutes: int
    heavy_from: Optional[datetime] = None


def decide(
    series: near_term_forecast.NearTermSeries,
    baseline: Optional[dict[datetime, float]],
) -> Optional[RainAlert]:
    runs = near_term_forecast.rain_periods(series.steps, constants.rain_starting_rate)
    qualifying = [run for run in runs if len(run) >= constants.min_wet_steps]
    if not qualifying:
        return None

    run = qualifying[0]
    alert = RainAlert(
        kind=HEAVY,
        starts_at=run[0].time,
        peak_rate=near_term_forecast.peak_rate(run),
        minutes=len(run) * near_term_forecast.STEP_MINUTES,
    )

    hours = {step.time.replace(minute=0, second=0, microsecond=0) for step in run}
    covered = baseline is not None and any(hour in baseline for hour in hours)
    forecast_called = covered and bool(hours & forecast_rain_hours(baseline))

    trusted_until = series.created_at + timedelta(minutes=constants.heavy_rain_trusted_minutes)
    trusted_steps = [step for step in run if step.time <= trusted_until]
    heavy_periods = [
        period for period in near_term_forecast.rain_periods(trusted_steps, constants.heavy_rain_rate)
        if len(period) >= constants.min_wet_steps
    ]
    trusted_peak = max((step.rate for step in trusted_steps), default=0.0)
    if heavy_periods and (not forecast_called or trusted_peak >= constants.very_heavy_rain_rate):
        return alert._replace(heavy_from=heavy_periods[0][0].time, peak_rate=trusted_peak)

    if not covered or forecast_called:
        return None
    return alert._replace(kind=UNFORESEEN)


def forecast_rain_hours(baseline: dict[datetime, float]) -> set[datetime]:
    #Hours the morning forecast called rain, plus single dry hours between two of them
    rainy = {hour for hour, chance in baseline.items()
             if chance >= constants.min_precipitation_probability}
    one_hour = timedelta(hours=1)
    gaps = {hour + one_hour for hour in rainy if hour + 2 * one_hour in rainy}
    return rainy | gaps


def same_episode(alert: RainAlert, last_kind: str, last_starts: datetime, last_ends: datetime) -> bool:
    # to avoid alerting twice for the same rain
    if alert.kind == HEAVY and last_kind == UNFORESEEN:
        return False
    gap = timedelta(minutes=constants.rain_episode_gap_minutes)
    alert_ends = alert.starts_at + timedelta(minutes=alert.minutes)
    return alert.starts_at <= last_ends + gap and alert_ends >= last_starts


WATCHED_AREAS = [
    area_obj for area_obj in area.areas.values() if near_term_forecast.is_covered(area_obj)
]

CHECK_INTERVAL_SECONDS = 10 * 60
FIRST_CHECK_AFTER_SECONDS = 60


def _in_overnight_window(local_now: datetime, start: int, end: int) -> bool:
    return local_now.hour >= start or local_now.hour < end


def in_quiet_hours(local_now: datetime) -> bool:
    return _in_overnight_window(
        local_now, constants.quiet_hours_start, constants.quiet_hours_end)


def in_radar_pause(local_now: datetime) -> bool:
    return _in_overnight_window(
        local_now, constants.radar_pause_start, constants.radar_pause_end)


def baseline_cutoff(area_obj: area.Area, local_now: datetime) -> datetime:
    """The instant whose forecast the reader would have seen.

    After the last morning push, that is the run it was built from, the earlier
    pushes are at most one MET update older, which rarely changes a rain call.
    """
    # the last push before alerts can start, later pushes only get alerts
    # once they are out, and are compared against this forecast too
    last_early_push = max(
        at for at in constants.morning_push_times if at.hour < constants.quiet_hours_end
    )
    sent_at = datetime.combine(local_now.date(), last_early_push, tzinfo=local_now.tzinfo)
    return local_now if local_now < sent_at else sent_at


def told_with_radar(
    area_obj: area.Area, baseline: Optional[dict[datetime, float]], cutoff: datetime
) -> Optional[dict[datetime, float]]:
    """The morning forecast corrected by the radar"""
    if baseline is None:
        return None
    radar = near_term_forecast.latest_series(area_obj, as_of=cutoff)
    if radar is None or not near_term_forecast.is_fresh(radar, cutoff):
        return baseline
    return near_term_forecast.apply_radar(baseline, near_term_forecast.radar_hours(radar))


def duration_text(minutes: int) -> str:
    """110 -> "1h 50min", 120 -> "2h", 45 -> "45min"."""
    hours, rest = minutes // 60, minutes % 60
    if not hours:
        return f"{rest}min"
    return f"{hours}h {rest}min" if rest else f"{hours}h"


def alert_text(alert: RainAlert, area_obj: area.Area, kind: str = "rain") -> tuple[str, str]:
    timezone = area_obj.region.timezone
    when = near_term_forecast.local_hhmm(alert.starts_at, timezone)
    if alert.kind == HEAVY:
        title = f"Heavy {kind} incoming"
        heavy_when = near_term_forecast.local_hhmm(alert.heavy_from, timezone)
        if heavy_when == when:
            body = (f"{alert.peak_rate:g} mm/h from about {when} in "
                    f"{area_obj.display_name}, for around {duration_text(alert.minutes)}.")
        else:
            body = (f"{kind.capitalize()} from about {when} in {area_obj.display_name}, heavy from about "
                    f"{heavy_when} (up to {alert.peak_rate:g} mm/h), for around {duration_text(alert.minutes)}.")
    else:
        title = f"{kind.capitalize()} the forecast missed"
        body = (f"{kind.capitalize()} from about {when} in "
                f"{area_obj.display_name} ({alert.peak_rate:g} mm/h, around "
                f"{duration_text(alert.minutes)}). This morning's forecast did not "
                "call for it.")
    return title, body


def check_area_for_rain(area_obj: area.Area) -> Optional[RainAlert]:
    """Check for unpredicted rain and alert if so"""
    local_now = area_obj.region.now()
    if in_radar_pause(local_now):
        return None

    series = near_term_forecast.fetch_and_store(area_obj)
    if series is None:
        return None

    if in_quiet_hours(local_now):
        log.debug("%s is in quiet hours, not sending",
                  area_obj.display_name)
        return None

    cutoff = baseline_cutoff(area_obj, local_now)
    baseline = told_with_radar(
        area_obj, db.morning_baseline_precipitation(area_obj, cutoff), cutoff)

    alert = decide(series, baseline)
    if alert is None:
        return None

    last = db.last_rain_alert(area_obj)
    if last is not None and same_episode(alert, *last):
        log.info("Rain alert for %s suppressed, same rain as the last alert", area_obj.display_name)
        return None

    start_of_today, _ = db.local_day_bounds(area_obj, local_now.date())
    if alert.kind == UNFORESEEN and db.rain_alerts_sent_since(area_obj, UNFORESEEN, start_of_today) >= constants.max_unforeseen_alerts_per_day:
        log.info("Rain alert for %s suppressed, enough forecast-missed alerts today", area_obj.display_name)
        return None

    title, body = alert_text(alert, area_obj, assistant.precipitation_kind_next_hours(area_obj))
    recipients = web_push.send_to_rain_subscribers(area_obj, title, body)
    db.log_rain_alert(area_obj, alert.kind, alert.starts_at,
                      alert.starts_at + timedelta(minutes=alert.minutes), alert.peak_rate, recipients)
    return alert


async def notify_telegram_subscribers(area_obj: area.Area, alert: RainAlert, bot: Bot) -> None:
    _, body = alert_text(alert, area_obj, assistant.precipitation_kind_next_hours(area_obj))
    for user_id in db.dynamic_update_users():
        if user_id not in TEST_USERS:
            continue
        if db.fetch_user_location(user_id) != area_obj.id:
            continue
        try:
            await bot.send_message(user_id, text=body)
        except Exception:
            log.exception("Could not send rain alert to %s", user_id)


async def watch(bot: Optional[Bot]) -> None:
    for area_obj in WATCHED_AREAS:
        try:
            # blocking network and database work, off the event loop
            alert = await asyncio.to_thread(check_area_for_rain, area_obj)
        except Exception:
            log.exception("Rain watch failed for %s", area_obj.display_name)
            continue
        if alert is not None and bot is not None:
            await notify_telegram_subscribers(area_obj, alert, bot)


def schedule(bot: Optional[Bot]) -> list:
    return [
        scheduler.run_repeating(
            lambda: watch(bot),
            interval_seconds=CHECK_INTERVAL_SECONDS,
            first_seconds=FIRST_CHECK_AFTER_SECONDS,
            name="radar-rain-watch",
        )
    ]
