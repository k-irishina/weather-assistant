from datetime import date, datetime, time, timedelta
from typing import Optional, TypedDict, NamedTuple

import psycopg_pool
from psycopg.conninfo import make_conninfo

import analysis_constants
import area
import app_config

database_config = app_config.database
pool_config = database_config["pool"]


if database_config.get("url"):
    strconn = make_conninfo(database_config["url"])
else:
    strconn = make_conninfo(
        dbname=database_config["name"],
        user=database_config["user"],
        host=database_config["host"],
        password=database_config["password"],
        port=database_config["port"],
    )

connpool = psycopg_pool.ConnectionPool(
    conninfo=strconn, timeout=pool_config["timeout"], max_size=pool_config["max_size"]
)


def local_day_bounds(area: area.Area, target_date: date) -> tuple[datetime, datetime]:
    timezone = area.region.timezone
    start = datetime.combine(target_date, time.min, tzinfo=timezone)
    end = datetime.combine(target_date + timedelta(days=1), time.min, tzinfo=timezone)
    return start, end


class WindReading(NamedTuple):
    speed: Optional[float]
    gust: Optional[float]
    percentile_10: Optional[float]
    percentile_90: Optional[float]
    direction: Optional[float] = None


class ForecastFetch(NamedTuple):
    last_modified: datetime
    expire_time: datetime


def insert_forecast_rows(created_at, area: area.Area, rows) -> int:
    values = [(created_at, forecast_time, area.id, data) for forecast_time, data in rows]
    if not values:
        return 0
    with connpool.connection() as conn:
        with conn.cursor() as cur:
            cur.executemany(
                """
                INSERT INTO forecast_complete(forecast_created_at, forecast_time, area, forecast_data)
                VALUES(%s, %s, %s, %s)
                ON CONFLICT (area, forecast_created_at, forecast_time) DO NOTHING
                """,
                values,
            )
        conn.commit()
    return len(values)


def select_forecast_run(area: area.Area, issued_before: datetime, until: datetime):
    query = """
                SELECT forecast_created_at, forecast_time, forecast_data
                FROM forecast_complete
                WHERE area = %(area)s
                  AND forecast_created_at = (
                      SELECT MAX(forecast_created_at)
                      FROM forecast_complete
                      WHERE forecast_created_at <= %(issued_before)s
                        AND area = %(area)s
                  )
                  AND forecast_time < %(until)s
            """

    timezone = area.region.timezone
    with connpool.connection() as conn:
        with conn.cursor() as cursor:
            cursor.execute(
                query,
                {
                    "area": area.id,
                    "issued_before": issued_before,
                    "until": until,
                },
            )
            records = cursor.fetchall()

            formatted_records = []
            for created_at, forecast_time, data in records:
                formatted_records.append(
                    {
                        "created_at": created_at.astimezone(timezone).strftime(
                            "%Y-%m-%d %H:%M:%S"
                        ),
                        "forecast_time": forecast_time.astimezone(timezone).strftime(
                            "%Y-%m-%d %H:%M:%S"
                        ),
                        "data": data,
                    }
                )

    return formatted_records


def select_related_temperatures(area: area.Area, date):
    periods = analysis_constants.forecast_period_hours
    day_start, day_end = local_day_bounds(area, date)
    query = """
    WITH period_hours AS (
        SELECT * FROM unnest(%(names)s::text[], %(hours)s::int[]) AS p(time_period, hour)
    ),
    latest_rows AS (
        SELECT forecast_data,
               EXTRACT(HOUR FROM forecast_time AT TIME ZONE %(tz)s)::int AS local_hour
        FROM forecast_complete
        WHERE area = %(area)s
          AND forecast_time >= %(day_start)s AND forecast_time < %(day_end)s
          AND id IN (
              SELECT MAX(id)
              FROM forecast_complete
              WHERE area = %(area)s
                AND forecast_time >= %(day_start)s AND forecast_time < %(day_end)s
              GROUP BY forecast_time
          )
    )
    SELECT period_hours.time_period,
           ROUND(AVG((forecast_data->>'air_temperature')::numeric), 1) AS avg_temperature
    FROM latest_rows
    JOIN period_hours ON period_hours.hour = latest_rows.local_hour
    GROUP BY period_hours.time_period;
"""

    with connpool.connection() as conn:
        with conn.cursor() as cursor:
            cursor.execute(
                query,
                {
                    "tz": str(area.region.timezone),
                    "area": area.id,
                    "day_start": day_start,
                    "day_end": day_end,
                    "names": [name for name, (hours, _) in periods.items() for _hour in hours],
                    "hours": [hour for hours, _ in periods.values() for hour in hours],
                },
            )
            formatted_results = {
                time_period: {"avg_temperature": avg}
                for time_period, avg in cursor.fetchall()
            }

    # in case of missing data
    for time_period in periods:
        formatted_results.setdefault(time_period, {"avg_temperature": None})

    return formatted_results


def evaluate_clouds(
    area: area.Area,
    date: date,
    sunrise: time,
    sunset: time,
) -> tuple[dict[time, float], dict[time, float]]:
    timezone = str(area.region.timezone)
    day_start, day_end = local_day_bounds(area, date)
    with connpool.connection() as conn:
        with conn.cursor() as cursor:
            query = """
                    WITH latest_data AS (
                        SELECT forecast_time, forecast_data->>'cloud_area_fraction' AS clouds_total,
                        forecast_data->>'cloud_area_fraction_low' AS clouds_low,
                        forecast_data->>'cloud_area_fraction_medium' AS clouds_medium
                        FROM forecast_complete
                        WHERE forecast_time >= %(day_start)s AND forecast_time < %(day_end)s
                          AND (forecast_time AT TIME ZONE %(tz)s)::time BETWEEN %(sunrise)s AND %(sunset)s
                          AND area = %(area)s
                          AND id IN (
                              SELECT MAX(id)
                              FROM forecast_complete
                              WHERE forecast_time >= %(day_start)s AND forecast_time < %(day_end)s
                                AND area = %(area)s
                              GROUP BY forecast_time
                          )
                    )
                    SELECT (forecast_time AT TIME ZONE %(tz)s)::time,
                           clouds_total::numeric, clouds_low::numeric, clouds_medium::numeric
                    FROM latest_data
                    ORDER BY forecast_time;
                """
            cursor.execute(
                query,
                {
                    "tz": timezone,
                    "day_start": day_start,
                    "day_end": day_end,
                    "sunrise": sunrise.strftime("%H:%M:%S"),
                    "sunset": sunset.strftime("%H:%M:%S"),
                    "area": area.id,
                },
            )
            results = cursor.fetchall()

            sunny_hours = {
                hour: total
                for hour, total, low, medium in results
                if analysis_constants.is_sunny(total, low, medium)
            }
            overcast_hours = {
                hour: total
                for hour, total, low, medium in results
                if total is not None and float(total) >= analysis_constants.max_total_clouds_when_weighted
            }

    return sunny_hours, overcast_hours


def hourly_precipitation(
    area: area.Area, date: date, window: str, field: str
) -> dict[time, float]:
    # latest stored value per hour from a next_1_hours/next_6_hours block
    timezone = str(area.region.timezone)
    day_start, day_end = local_day_bounds(area, date)
    with connpool.connection() as conn:
        with conn.cursor() as cursor:
            query = """
                    WITH latest_data AS (
                    SELECT forecast_time, forecast_data->%(window)s->>%(field)s AS precip
                        FROM forecast_complete
                        WHERE forecast_time >= %(day_start)s AND forecast_time < %(day_end)s
                          AND area = %(area)s
                          AND id IN (
                              SELECT MAX(id)
                              FROM forecast_complete
                              WHERE forecast_time >= %(day_start)s AND forecast_time < %(day_end)s
                                AND area = %(area)s
                              GROUP BY forecast_time
                          )
                    )
                    SELECT (forecast_time AT TIME ZONE %(tz)s)::time, precip::numeric
                    FROM latest_data
                    WHERE precip IS NOT NULL
                    ORDER BY forecast_time;
                """
            cursor.execute(
                query,
                {
                    "tz": timezone,
                    "day_start": day_start,
                    "day_end": day_end,
                    "area": area.id,
                    "window": window,
                    "field": field,
                },
            )
            results = cursor.fetchall()

    return {row[0]: float(row[1]) for row in results}


def evaluate_wind(area: area.Area, date: date) -> dict[time, WindReading]:
    timezone = str(area.region.timezone)
    day_start, day_end = local_day_bounds(area, date)
    with connpool.connection() as conn:
        with conn.cursor() as cursor:
            query = """
                WITH latest_data AS (
                    SELECT forecast_time,
                           forecast_data->>'wind_speed' AS wind_speed,
                           forecast_data->>'wind_speed_of_gust' AS gust,
                           forecast_data->>'wind_speed_percentile_10' AS p10,
                           forecast_data->>'wind_speed_percentile_90' AS p90,
                           forecast_data->>'wind_from_direction' AS direction
                    FROM forecast_complete
                    WHERE forecast_time >= %(day_start)s AND forecast_time < %(day_end)s
                      AND area = %(area)s
                      AND id IN (
                          SELECT MAX(id)
                          FROM forecast_complete
                          WHERE forecast_time >= %(day_start)s AND forecast_time < %(day_end)s
                            AND area = %(area)s
                          GROUP BY forecast_time
                      )
                )
                SELECT (forecast_time AT TIME ZONE %(tz)s)::time,
                       wind_speed::numeric, gust::numeric, p10::numeric, p90::numeric, direction::numeric
                FROM latest_data
                ORDER BY forecast_time;
            """
            cursor.execute(
                query,
                {
                    "tz": timezone,
                    "day_start": day_start,
                    "day_end": day_end,
                    "area": area.id,
                },
            )
            return {
                hour: WindReading(speed=speed, gust=gust, percentile_10=p10, percentile_90=p90, direction=direction)
                for hour, speed, gust, p10, p90, direction in cursor.fetchall()
            }


def hourly_temperatures(area: area.Area, date: date, field: str = "air_temperature") -> dict[time, float]:
    timezone = str(area.region.timezone)
    day_start, day_end = local_day_bounds(area, date)
    with connpool.connection() as conn:
        with conn.cursor() as cursor:
            cursor.execute(
                """
                SELECT (forecast_time AT TIME ZONE %(tz)s)::time,
                       (forecast_data->>%(field)s)::numeric
                FROM forecast_complete
                WHERE forecast_time >= %(day_start)s AND forecast_time < %(day_end)s
                  AND area = %(area)s
                  AND id IN (
                      SELECT MAX(id)
                      FROM forecast_complete
                      WHERE forecast_time >= %(day_start)s AND forecast_time < %(day_end)s
                        AND area = %(area)s
                      GROUP BY forecast_time
                  )
                  AND forecast_data->>%(field)s IS NOT NULL
                ORDER BY forecast_time
                """,
                {"tz": timezone, "day_start": day_start, "day_end": day_end, "area": area.id, "field": field},
            )
            return dict(cursor.fetchall())


def hourly_symbols(area: area.Area, date: date) -> dict[time, str]:
    timezone = str(area.region.timezone)
    day_start, day_end = local_day_bounds(area, date)
    with connpool.connection() as conn:
        with conn.cursor() as cursor:
            cursor.execute(
                """
                SELECT (forecast_time AT TIME ZONE %(tz)s)::time,
                       forecast_data->'next_1_hours'->>'symbol_code'
                FROM forecast_complete
                WHERE forecast_time >= %(day_start)s AND forecast_time < %(day_end)s
                  AND area = %(area)s
                  AND id IN (
                      SELECT MAX(id)
                      FROM forecast_complete
                      WHERE forecast_time >= %(day_start)s AND forecast_time < %(day_end)s
                        AND area = %(area)s
                      GROUP BY forecast_time
                  )
                  AND forecast_data->'next_1_hours'->>'symbol_code' IS NOT NULL
                ORDER BY forecast_time
                """,
                {"tz": timezone, "day_start": day_start, "day_end": day_end, "area": area.id},
            )
            return dict(cursor.fetchall())


def highest_uv_index(area: area.Area, date: date):
    timezone = str(area.region.timezone)
    day_start, day_end = local_day_bounds(area, date)
    with connpool.connection() as conn:
        with conn.cursor() as cursor:
            query = """
                    SELECT MAX((forecast_data->>'ultraviolet_index_clear_sky')::numeric) AS uv_index
                    FROM forecast_complete
                    WHERE forecast_time >= %(day_start)s AND forecast_time < %(day_end)s
                      AND area = %(area)s
                      AND id IN (
                          SELECT MAX(id)
                          FROM forecast_complete
                          WHERE forecast_time >= %(day_start)s AND forecast_time < %(day_end)s
                            AND area = %(area)s
                          GROUP BY forecast_time
                      )
                """
            cursor.execute(
                query,
                {
                    "tz": timezone,
                    "day_start": day_start,
                    "day_end": day_end,
                    "area": area.id,
                },
            )
            results = cursor.fetchone()
            uv_result = results[0]
            return uv_result


def store_city_sunset_sunrise_times(
    area: area.Area, date: date, sunrise: datetime, sunset: datetime
):
    region_id = area.region.region_id
    with connpool.connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "DELETE FROM sunrise WHERE region_id = %s;",
                (region_id,)
            )
            
            cur.execute(
                """
                INSERT INTO sunrise(sunrise_time, sunset_time, for_date, region_id)
                VALUES(%s, %s, %s, %s);
                """,
                (sunrise, sunset, date, region_id),
            )
            conn.commit()


def update_user_location(user_id, area: area.Area):
    with connpool.connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO app_profiles(user_id, area) 
                VALUES(%s, %s) 
                ON CONFLICT (user_id) DO UPDATE SET area = EXCLUDED.area;
                """,
                (user_id, area.id),
            )
            conn.commit()


def fetch_user_location(user_id) -> int:
    with connpool.connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT area 
                FROM app_profiles 
                WHERE user_id = %s
                """,
                (user_id,),
            )
            result = cur.fetchone()
            if result is None or result[0] not in area.areas:
                return analysis_constants.default_area_id # user has no location assigned, using default
            return result[0]


def log_forecast(created_at, modified, expires, area: area.Area):
    values = {"created": created_at, "modified": modified, "expires": expires, "area": area.id}
    with connpool.connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                UPDATE forecast_update_log
                SET forecast_created_at = %(created)s,
                    forecast_last_modified = %(modified)s,
                    forecast_expire_time = %(expires)s,
                    forecast_checked_at = now()
                WHERE area = %(area)s
                """,
                values,
            )
            if cur.rowcount == 0:
                cur.execute(
                    """
                    INSERT INTO forecast_update_log(forecast_created_at, forecast_last_modified,
                                                    forecast_expire_time, area, forecast_checked_at)
                    VALUES (%(created)s, %(modified)s, %(expires)s, %(area)s, now())
                    """,
                    values,
                )
        conn.commit()


def record_forecast_check(area: area.Area, expires: Optional[datetime]) -> None:
    with connpool.connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                UPDATE forecast_update_log
                SET forecast_checked_at = now(),
                    forecast_expire_time = COALESCE(%(expires)s, forecast_expire_time)
                WHERE area = %(area)s
                """,
                {"expires": expires, "area": area.id},
            )
        conn.commit()


def latest_forecast_check_at(area: area.Area) -> Optional[datetime]:
    with connpool.connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT COALESCE(forecast_checked_at, forecast_created_at)
                FROM forecast_update_log
                WHERE area = %s
                ORDER BY id DESC
                LIMIT 1
                """,
                (area.id,),
            )
            row = cur.fetchone()
            return row[0] if row else None


def forecast_update_log(area: area.Area) -> Optional[ForecastFetch]:
    with connpool.connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT forecast_last_modified, forecast_expire_time
                FROM forecast_update_log
                WHERE area = %s
                ORDER BY id DESC
                LIMIT 1
                """,
                (area.id,),
            )
            result = cur.fetchone()
            if result is None:
                return None
            return ForecastFetch(result[0], result[1])


class SunriseTimes(TypedDict):
    sunrise_time: time
    sunset_time: time

def local_sun_times(area: area.Area, sunrise: datetime, sunset: datetime) -> SunriseTimes:
    tz = area.region.timezone
    return SunriseTimes(sunrise_time=sunrise.astimezone(tz).time(), sunset_time=sunset.astimezone(tz).time())


def fetch_sunrise_sunset(area: area.Area, target_date: date) -> Optional[SunriseTimes]:
    with connpool.connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                        SELECT sunrise_time, sunset_time
                        FROM sunrise
                        WHERE for_date = %s
                            AND region_id = %s
                        """,
                (target_date, area.region.region_id),
            )
            row = cur.fetchone()
            return local_sun_times(area, *row) if row else None


def reuse_sun_times_for(area: area.Area, target_date: date) -> None:
    with connpool.connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "UPDATE sunrise SET for_date = %s WHERE region_id = %s",
                (target_date, area.region.region_id),
            )
        conn.commit()


def sunset_forecast(area: area.Area, sunset: datetime) -> Optional[dict]:
    with connpool.connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT forecast_created_at,
                       forecast_data->>'cloud_area_fraction_low',
                       forecast_data->>'cloud_area_fraction_medium',
                       forecast_data->>'cloud_area_fraction_high',
                       forecast_data->>'fog_area_fraction',
                       forecast_data->'next_1_hours'->'details'->>'precipitation_amount'
                FROM forecast_complete
                WHERE area = %s
                  AND forecast_time = %s
                  AND forecast_created_at <= %s
                ORDER BY forecast_created_at DESC, id DESC
                LIMIT 1
                """,
                (
                    area.id,
                    sunset.replace(minute=0, second=0, microsecond=0),
                    sunset - timedelta(hours=2),
                ),
            )
            row = cur.fetchone()
    if row is None:
        return None
    created_at, *values = row
    low, medium, high, fog, precipitation = [None if value is None else float(value) for value in values]
    return {
        "forecast_created_at": created_at,
        "clouds_low": low,
        "clouds_medium": medium,
        "clouds_high": high,
        "fog": fog,
        "precipitation_mm": precipitation,
    }


def save_sunset_rating(
    area_id: int, for_date: date, rating: str, forecast: Optional[dict], verdict: Optional[str]
) -> None:
    forecast = forecast or {}
    with connpool.connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO sunset_log(area, for_date, rating, forecast_created_at, clouds_low,
                                       clouds_medium, clouds_high, fog, precipitation_mm, verdict)
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                ON CONFLICT (area, for_date) DO UPDATE SET
                    rating = EXCLUDED.rating,
                    forecast_created_at = EXCLUDED.forecast_created_at,
                    clouds_low = EXCLUDED.clouds_low,
                    clouds_medium = EXCLUDED.clouds_medium,
                    clouds_high = EXCLUDED.clouds_high,
                    fog = EXCLUDED.fog,
                    precipitation_mm = EXCLUDED.precipitation_mm,
                    verdict = EXCLUDED.verdict,
                    rated_at = now()
                """,
                (
                    area_id, for_date, rating,
                    forecast.get("forecast_created_at"),
                    forecast.get("clouds_low"),
                    forecast.get("clouds_medium"),
                    forecast.get("clouds_high"),
                    forecast.get("fog"),
                    forecast.get("precipitation_mm"),
                    verdict,
                ),
            )
        conn.commit()


def toggle_updates(user_id) -> bool:
    with connpool.connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO app_profiles(user_id, dynamic_sun_updates)
                VALUES (%s, TRUE)
                ON CONFLICT (user_id) DO UPDATE
                SET dynamic_sun_updates = NOT COALESCE(app_profiles.dynamic_sun_updates, FALSE)
                RETURNING dynamic_sun_updates
                """,
                (user_id,),
            )
            enabled = cur.fetchone()[0]
            conn.commit()
            return enabled


def dynamic_update_users() -> list:
    with connpool.connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """SELECT user_id FROM app_profiles WHERE dynamic_sun_updates = TRUE"""
            )
            result = cur.fetchall()
            result_list = []
            for res in result:
                result_list.append(res[0])
            return result_list


class WebSubscription(NamedTuple):
    endpoint: str
    p256dh: str
    auth: str
    is_admin: bool = False
    area: Optional[int] = None
    rain_alerts: bool = False
    morning_push_at: Optional[time] = None
    weekend_morning_push: bool = True


def save_web_subscription(endpoint: str, p256dh: str, auth: str, area: area.Area):
    with connpool.connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO web_subscriptions(endpoint, p256dh, auth, area, last_seen)
                VALUES(%s, %s, %s, %s, now())
                ON CONFLICT (endpoint) DO UPDATE SET
                    p256dh = EXCLUDED.p256dh,
                    auth = EXCLUDED.auth,
                    area = EXCLUDED.area,
                    last_seen = now();
                """,
                (endpoint, p256dh, auth, area.id),
            )
            conn.commit()


def web_subscriptions_for_area(area: area.Area) -> list[WebSubscription]:
    with connpool.connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT endpoint, p256dh, auth, is_admin
                FROM web_subscriptions
                WHERE area = %s
                """,
                (area.id,),
            )
            return [WebSubscription(*row) for row in cur.fetchall()]


def morning_subscriptions_for_area(
    area: area.Area, at: time, weekend: bool
) -> list[WebSubscription]:
    with connpool.connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT endpoint, p256dh, auth, is_admin
                FROM web_subscriptions
                WHERE area = %(area)s AND morning_push_at = %(at)s
                  AND (NOT %(weekend)s OR weekend_morning_push)
                """,
                {"area": area.id, "at": at, "weekend": weekend},
            )
            return [WebSubscription(*row) for row in cur.fetchall()]


def set_morning_push_at(endpoint: str, at: time) -> bool:
    with connpool.connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                UPDATE web_subscriptions
                SET morning_push_at = %s, last_seen = now()
                WHERE endpoint = %s
                """,
                (at, endpoint),
            )
            updated = cur.rowcount
        conn.commit()
    return updated > 0


def set_weekend_morning_push(endpoint: str, enabled: bool) -> bool:
    with connpool.connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                UPDATE web_subscriptions
                SET weekend_morning_push = %s, last_seen = now()
                WHERE endpoint = %s
                """,
                (enabled, endpoint),
            )
            updated = cur.rowcount
        conn.commit()
    return updated > 0


def find_web_subscription(endpoint: str) -> Optional[WebSubscription]:
    with connpool.connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT endpoint, p256dh, auth, is_admin, area, rain_alerts, morning_push_at,
                       weekend_morning_push
                FROM web_subscriptions
                WHERE endpoint = %s
                """,
                (endpoint,),
            )
            row = cur.fetchone()
            return WebSubscription(*row) if row else None


def mark_web_subscription_seen(endpoint: str) -> None:
    with connpool.connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """UPDATE web_subscriptions SET last_seen = now() WHERE endpoint = %s""",
                (endpoint,),
            )
        conn.commit()


def delete_web_subscription(endpoint: str) -> None:
    with connpool.connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """DELETE FROM web_subscriptions WHERE endpoint = %s""",
                (endpoint,),
            )
            conn.commit()


def update_web_subscription_area(endpoint: str, area: area.Area) -> bool:
    """Point a browser's subscription at a different area. False if unknown."""
    with connpool.connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                UPDATE web_subscriptions
                SET area = %s, last_seen = now()
                WHERE endpoint = %s
                """,
                (area.id, endpoint),
            )
            updated = cur.rowcount
        conn.commit()
    return updated > 0


def areas_with_web_subscribers() -> list[int]:
    # we only care for areas that have people subscribed
    with connpool.connection() as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT DISTINCT area FROM web_subscriptions")
            return [row[0] for row in cur.fetchall()]


def insert_near_term_forecast_run(
    created_at, area: area.Area, radar_coverage, peak_rate, total_precipitation, series
) -> bool:
    """Store one near-term forecast run. False means we already had it."""
    with connpool.connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO near_term_forecast(created_at, area, radar_coverage,
                                    peak_precipitation_rate, total_precipitation, series)
                VALUES(%s, %s, %s, %s, %s, %s)
                ON CONFLICT (area, created_at) DO NOTHING
                """,
                (
                    created_at,
                    area.id,
                    radar_coverage,
                    peak_rate,
                    total_precipitation,
                    series,
                ),
            )
            stored = cur.rowcount
        conn.commit()
    return stored > 0


def latest_near_term_forecast_run(area: area.Area, as_of: Optional[datetime] = None):
    with connpool.connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT created_at, radar_coverage, series
                FROM near_term_forecast
                WHERE area = %(area)s
                  AND (%(as_of)s::timestamptz IS NULL OR created_at <= %(as_of)s)
                ORDER BY created_at DESC
                LIMIT 1
                """,
                {"area": area.id, "as_of": as_of},
            )
            return cur.fetchone()


def set_rain_alerts(endpoint: str, enabled: bool) -> bool:
    """Opt web in or out of radar rain alerts. False if unknown."""
    with connpool.connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                UPDATE web_subscriptions
                SET rain_alerts = %s, last_seen = now()
                WHERE endpoint = %s
                """,
                (enabled, endpoint),
            )
            updated = cur.rowcount
        conn.commit()
    return updated > 0


def rain_alert_subscriptions_for_area(
    area_obj: area.Area, local_time: time
) -> list[WebSubscription]:
    """Rain alert subscribers who have already had their morning forecast."""
    with connpool.connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT endpoint, p256dh, auth, is_admin
                FROM web_subscriptions
                WHERE area = %s AND rain_alerts = TRUE AND morning_push_at <= %s
                """,
                (area_obj.id, local_time),
            )
            return [WebSubscription(*row) for row in cur.fetchall()]


def morning_baseline_precipitation(
    area_obj: area.Area, issued_before: datetime
) -> Optional[dict[datetime, float]]:
    _, end_of_today = local_day_bounds(area_obj, issued_before.date())
    with connpool.connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT forecast_time,
                       (forecast_data->'next_1_hours'->>'probability_of_precipitation')::numeric
                FROM forecast_complete
                WHERE area = %(area)s
                  AND forecast_time < %(end_of_today)s
                  AND forecast_created_at = (
                      SELECT MAX(forecast_created_at)
                      FROM forecast_complete
                      WHERE area = %(area)s
                        AND forecast_created_at <= %(issued_before)s
                  )
                """,
                {"area": area_obj.id, "issued_before": issued_before, "end_of_today": end_of_today},
            )
            rows = cur.fetchall()

    if not rows:
        return None
    return {
        forecast_time: float(probability)
        for forecast_time, probability in rows
        if probability is not None
    }


def last_rain_alert(area_obj: area.Area) -> Optional[tuple[str, datetime, datetime]]:
    with connpool.connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT kind, starts_at, COALESCE(ends_at, starts_at)
                FROM rain_alert_log
                WHERE area = %s
                ORDER BY sent_at DESC
                LIMIT 1
                """,
                (area_obj.id,),
            )
            return cur.fetchone()


def rain_alerts_sent_since(area_obj: area.Area, kind: str, since: datetime) -> int:
    with connpool.connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT count(*)
                FROM rain_alert_log
                WHERE area = %s AND kind = %s AND sent_at >= %s
                """,
                (area_obj.id, kind, since),
            )
            return cur.fetchone()[0]


def log_rain_alert(
    area_obj: area.Area, kind: str, starts_at: datetime, ends_at: datetime,
    peak_rate: float, recipients: int,
) -> None:
    with connpool.connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO rain_alert_log(area, kind, starts_at, ends_at, peak_rate, recipients)
                VALUES(%s, %s, %s, %s, %s, %s)
                """,
                (area_obj.id, kind, starts_at, ends_at, peak_rate, recipients),
            )
            conn.commit()


def save_location_request(latitude: float, longitude: float) -> None:
    with connpool.connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO location_requests(latitude, longitude)
                VALUES(%s, %s)
                ON CONFLICT (latitude, longitude) DO UPDATE SET
                    requests = location_requests.requests + 1,
                    last_requested_at = now();
                """,
                (latitude, longitude),
            )
            conn.commit()


def admin_web_subscriptions() -> list[WebSubscription]:
    with connpool.connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT endpoint, p256dh, auth, is_admin
                FROM web_subscriptions
                WHERE is_admin
                """
            )
            return [WebSubscription(*row) for row in cur.fetchall()]


class RequestedArea(NamedTuple):
    area_id: int
    latitude: float
    longitude: float
    display_name: str
    municipality: str
    county: int
    county_name: str


def requested_areas() -> list[RequestedArea]:
    with connpool.connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT area_id, latitude, longitude, display_name, municipality, county, county_name
                FROM location_requests
                WHERE area_id IS NOT NULL
                ORDER BY area_id
                """
            )
            return [
                RequestedArea(area_id, float(latitude), float(longitude), name, municipality, county, county_name)
                for area_id, latitude, longitude, name, municipality, county, county_name in cur.fetchall()
            ]


def requested_areas_added_since(since: datetime) -> int:
    with connpool.connection() as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT count(*) FROM location_requests WHERE area_added_at >= %s", (since,))
            return cur.fetchone()[0]


def add_requested_area(
    latitude: float, longitude: float, display_name: str, municipality: str, county: int, county_name: str
) -> RequestedArea:
    # turns the stored request at this point into a temporary area
    with connpool.connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                UPDATE location_requests
                SET area_id = nextval('requested_area_ids'),
                    display_name = %(display_name)s,
                    municipality = %(municipality)s,
                    county = %(county)s,
                    county_name = %(county_name)s,
                    area_added_at = now()
                WHERE latitude = %(latitude)s AND longitude = %(longitude)s
                RETURNING area_id
                """,
                {
                    "latitude": latitude, "longitude": longitude, "display_name": display_name,
                    "municipality": municipality, "county": county, "county_name": county_name,
                },
            )
            area_id = cur.fetchone()[0]
            conn.commit()
            return RequestedArea(area_id, latitude, longitude, display_name, municipality, county, county_name)


def delete_requested_area(area_id: int) -> None:
    with connpool.connection() as conn:
        with conn.cursor() as cur:
            cur.execute("DELETE FROM location_requests WHERE area_id = %s", (area_id,))
            conn.commit()
