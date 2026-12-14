-- Execute these queries in your DB to create all necessary tables. --

CREATE TABLE forecast_complete(
             id SERIAL PRIMARY KEY,
             forecast_created_at timestamptz,
             forecast_time timestamptz,
             area integer,
             forecast_data jsonb,
             UNIQUE (area, forecast_created_at, forecast_time));

CREATE TABLE app_profiles(
             user_id bigint PRIMARY KEY,
             area integer,
             dynamic_sun_updates boolean);

CREATE TABLE forecast_update_log(
             id SERIAL PRIMARY KEY,
             forecast_created_at timestamptz NOT NULL,
             forecast_last_modified timestamptz,
             forecast_expire_time timestamptz,
             area integer NOT NULL UNIQUE,
             forecast_checked_at timestamptz);

CREATE TABLE sunrise(
             id SERIAL PRIMARY KEY,
             sunrise_time timestamptz NOT NULL,
             sunset_time timestamptz NOT NULL,
             for_date date NOT NULL,
             region_id integer NOT NULL);

CREATE INDEX region_id_for_date ON sunrise(for_date, region_id);

CREATE INDEX idx_forecast_complete_area_time_id ON forecast_complete(area, forecast_time, id);

CREATE INDEX idx_forecast_complete_area_created ON forecast_complete(area, forecast_created_at DESC);

CREATE TABLE web_subscriptions(
             id SERIAL PRIMARY KEY,
             endpoint text UNIQUE NOT NULL,
             p256dh text NOT NULL,
             auth text NOT NULL,
             area integer NOT NULL DEFAULT 1,
             created_at timestamptz NOT NULL DEFAULT now(),
             last_seen timestamptz,
             is_admin boolean NOT NULL DEFAULT false,
             rain_alerts boolean NOT NULL DEFAULT false,
             morning_push_at time NOT NULL DEFAULT '07:15',
             weekend_morning_push boolean NOT NULL DEFAULT true);


CREATE TABLE near_term_forecast(
             id SERIAL PRIMARY KEY,
             created_at timestamptz NOT NULL,
             fetched_at timestamptz NOT NULL DEFAULT now(),
             area integer NOT NULL,
             radar_coverage text,
             peak_precipitation_rate numeric,
             total_precipitation numeric,
             -- [{"time": "2026-09-09T13:40:00+00:00", "rate": 0.2}, ...]
             series jsonb NOT NULL,
             UNIQUE (area, created_at));

CREATE INDEX idx_near_term_forecast_area_created
             ON near_term_forecast(area, created_at DESC);

CREATE TABLE rain_alert_log(
             id SERIAL PRIMARY KEY,
             area integer NOT NULL,
             sent_at timestamptz NOT NULL DEFAULT now(),
             kind text NOT NULL,
             starts_at timestamptz NOT NULL,
             ends_at timestamptz,
             peak_rate numeric NOT NULL,
             recipients integer NOT NULL DEFAULT 0);

CREATE INDEX idx_rain_alert_log_area_sent ON rain_alert_log(area, sent_at DESC);


CREATE SEQUENCE requested_area_ids START 1001;

CREATE TABLE location_requests(
             latitude numeric(5, 2) NOT NULL,
             longitude numeric(5, 2) NOT NULL,
             requests integer NOT NULL DEFAULT 1,
             first_requested_at timestamptz NOT NULL DEFAULT now(),
             last_requested_at timestamptz NOT NULL DEFAULT now(),
             -- set when the request became a temporary, forecast-only area
             area_id integer UNIQUE,
             display_name text,
             municipality text,
             county integer,
             county_name text,
             area_added_at timestamptz,
             PRIMARY KEY (latitude, longitude));

CREATE TABLE sunset_log(
             id SERIAL PRIMARY KEY,
             area integer NOT NULL,
             for_date date NOT NULL,
             rating text NOT NULL,
             forecast_created_at timestamptz,
             clouds_low numeric,
             clouds_medium numeric,
             clouds_high numeric,
             fog numeric,
             precipitation_mm numeric,
             verdict text,
             rated_at timestamptz NOT NULL DEFAULT now(),
             UNIQUE (area, for_date));
