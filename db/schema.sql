-- Aqua Aegis schema. Needs PostgreSQL 15+ (UNIQUE NULLS NOT DISTINCT).
-- Run once on an empty database:
--   psql "$DATABASE_URL" -v ON_ERROR_STOP=1 -f db/schema.sql
-- One transaction: either every object is created or none is.

BEGIN;

-- ===== Lab / CPCB data: label "Measured (lab)" =====

CREATE TABLE station (
    station_id TEXT PRIMARY KEY,
    name       TEXT NOT NULL,
    state      TEXT,
    district   TEXT,
    basin      TEXT,
    lat        DOUBLE PRECISION CHECK (lat BETWEEN -90 AND 90),    -- EPSG:4326
    lon        DOUBLE PRECISION CHECK (lon BETWEEN -180 AND 180)
);

CREATE TABLE sample (
    sample_id      BIGSERIAL PRIMARY KEY,
    station_id     TEXT NOT NULL REFERENCES station(station_id),
    sample_date    DATE,               -- NULL for annual min/max rows
    year           SMALLINT NOT NULL,
    stat           TEXT NOT NULL CHECK (stat IN ('min', 'max', 'inst')),
    temp_c         DOUBLE PRECISION,
    ph             DOUBLE PRECISION,
    ec_us_cm       DOUBLE PRECISION,   -- TODO: confirm unit and 25 C reference (open item 8)
    do_mg_l        DOUBLE PRECISION,
    bod_mg_l       DOUBLE PRECISION,
    nitrate_mg_l   DOUBLE PRECISION,   -- as N (nitrate-nitrogen), as the source columns say
    fecal_coliform DOUBLE PRECISION,   -- TODO: confirm MPN per 100 mL for CPCB events
    tds_mg_l       DOUBLE PRECISION,
    turbidity_ntu  DOUBLE PRECISION,
    source         TEXT NOT NULL,
    CHECK (sample_date IS NULL OR year = EXTRACT(YEAR FROM sample_date)),
    -- NULL dates count as equal, so reloading annual rows cannot duplicate them.
    -- etl.load stops and lists the rows if a file breaks (station, date) uniqueness.
    UNIQUE NULLS NOT DISTINCT (station_id, sample_date, year, stat, source)
);

-- "Derived": rainfall totals before the sample date, from gridded rainfall.
-- TODO: confirm unit (assumed mm), gridded product, and whether the sample day is included.
CREATE TABLE sample_context (
    sample_id BIGINT PRIMARY KEY REFERENCES sample(sample_id) ON DELETE CASCADE,
    rain_7d   DOUBLE PRECISION CHECK (rain_7d >= 0),
    rain_30d  DOUBLE PRECISION CHECK (rain_30d >= 0),
    rain_90d  DOUBLE PRECISION CHECK (rain_90d >= 0)
);

-- ===== Derived =====

CREATE TABLE wqi_result (
    sample_id      BIGINT NOT NULL REFERENCES sample(sample_id) ON DELETE CASCADE,
    wqi            DOUBLE PRECISION NOT NULL CHECK (wqi >= 0),
    band           TEXT NOT NULL,      -- no CHECK: band cut-offs are still an open item
    params_used    TEXT[] NOT NULL,
    method_version TEXT NOT NULL,
    PRIMARY KEY (sample_id, method_version)  -- old results survive a method change
);

-- Owner: Member 3 (GIS)
CREATE TABLE station_context (
    station_id      TEXT PRIMARY KEY REFERENCES station(station_id) ON DELETE CASCADE,
    utm_epsg        INTEGER NOT NULL CHECK (utm_epsg IN (32643, 32644)),
    district        TEXT,
    nearest_gpi_km  DOUBLE PRECISION CHECK (nearest_gpi_km >= 0),
    lu_urban_500m   DOUBLE PRECISION CHECK (lu_urban_500m BETWEEN 0 AND 1),
    lu_crop_500m    DOUBLE PRECISION CHECK (lu_crop_500m BETWEEN 0 AND 1),
    lu_forest_500m  DOUBLE PRECISION CHECK (lu_forest_500m BETWEEN 0 AND 1),
    lu_water_500m   DOUBLE PRECISION CHECK (lu_water_500m BETWEEN 0 AND 1),
    lu_other_500m   DOUBLE PRECISION CHECK (lu_other_500m BETWEEN 0 AND 1),
    lu_urban_1000m  DOUBLE PRECISION CHECK (lu_urban_1000m BETWEEN 0 AND 1),
    lu_crop_1000m   DOUBLE PRECISION CHECK (lu_crop_1000m BETWEEN 0 AND 1),
    lu_forest_1000m DOUBLE PRECISION CHECK (lu_forest_1000m BETWEEN 0 AND 1),
    lu_water_1000m  DOUBLE PRECISION CHECK (lu_water_1000m BETWEEN 0 AND 1),
    lu_other_1000m  DOUBLE PRECISION CHECK (lu_other_1000m BETWEEN 0 AND 1),
    lu_urban_3000m  DOUBLE PRECISION CHECK (lu_urban_3000m BETWEEN 0 AND 1),
    lu_crop_3000m   DOUBLE PRECISION CHECK (lu_crop_3000m BETWEEN 0 AND 1),
    lu_forest_3000m DOUBLE PRECISION CHECK (lu_forest_3000m BETWEEN 0 AND 1),
    lu_water_3000m  DOUBLE PRECISION CHECK (lu_water_3000m BETWEEN 0 AND 1),
    lu_other_3000m  DOUBLE PRECISION CHECK (lu_other_3000m BETWEEN 0 AND 1)
);

-- ===== Models (written by Member 2, ML) =====

CREATE TABLE model_run (
    run_id       BIGSERIAL PRIMARY KEY,
    experiment   TEXT NOT NULL,
    feature_set  TEXT NOT NULL,
    split_scheme TEXT NOT NULL,
    metrics_json JSONB NOT NULL,
    model_path   TEXT,
    created_at   TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE station_prediction (      -- "Predicted"
    sample_id  BIGINT NOT NULL REFERENCES sample(sample_id) ON DELETE CASCADE,
    run_id     BIGINT NOT NULL REFERENCES model_run(run_id),
    pred_class TEXT NOT NULL,
    pred_proba DOUBLE PRECISION CHECK (pred_proba BETWEEN 0 AND 1),
    shap_json  JSONB,                  -- "Association"
    PRIMARY KEY (sample_id, run_id)
);

-- ===== Sensor node: report section 7.2, copied as written =====

CREATE TABLE device (
    device_id         TEXT PRIMARY KEY,
    name              TEXT,
    location_desc     TEXT,
    water_source_type TEXT,            -- lab_rig | tank | pond | stream
    lat               DOUBLE PRECISION,
    lon               DOUBLE PRECISION,
    station_id        TEXT REFERENCES station(station_id),  -- nearest CPCB station, optional
    installed_at      TIMESTAMPTZ
);

CREATE TABLE device_calibration (
    cal_id         BIGSERIAL PRIMARY KEY,
    device_id      TEXT NOT NULL REFERENCES device(device_id),
    parameter      TEXT NOT NULL,      -- ph | ec | turbidity | temp
    points_json    JSONB NOT NULL,     -- [{"ref": 4.01, "volts": ..., "temp_c": ...}, ...]
    coeffs_json    JSONB NOT NULL,     -- e.g. {"v7": ..., "s25": ...}
    performed_at   TIMESTAMPTZ NOT NULL,
    performed_by   TEXT,
    validation_mae DOUBLE PRECISION,   -- error on an independent check point
    valid_until    TIMESTAMPTZ
);

-- Maintenance mode (report 9.6). Section 7.2 has no place to store it, so this ADDS one table
-- and changes none. Safe to re-run:  psql "$DATABASE_URL" -v ON_ERROR_STOP=1 -f db/add_device_maintenance.sql
-- Interface for the dashboard toggle (Member 4):
--   on:  INSERT INTO device_maintenance (device_id) VALUES ('node-01');
--   off: UPDATE device_maintenance SET ts_end = now() WHERE device_id = 'node-01' AND ts_end IS NULL;
CREATE TABLE IF NOT EXISTS device_maintenance (
    maintenance_id BIGSERIAL PRIMARY KEY,
    device_id      TEXT NOT NULL REFERENCES device(device_id),
    ts_start       TIMESTAMPTZ NOT NULL DEFAULT now(),
    ts_end         TIMESTAMPTZ,                      -- NULL = still on
    note           TEXT,
    CHECK (ts_end IS NULL OR ts_end >= ts_start)
);
-- at most one open window per device, so "off" is never ambiguous
CREATE UNIQUE INDEX IF NOT EXISTS device_maintenance_one_open
    ON device_maintenance (device_id) WHERE ts_end IS NULL;


CREATE TABLE sensor_reading (          -- "Measured (sensor)"
    reading_id    BIGSERIAL PRIMARY KEY,
    device_id     TEXT NOT NULL REFERENCES device(device_id),
    ts_device     TIMESTAMPTZ NOT NULL,
    ts_server     TIMESTAMPTZ NOT NULL DEFAULT now(),
    temp_c        REAL,
    ph            REAL,
    ec_us_cm_25c  REAL,
    turbidity_ntu REAL,
    v_ph          REAL,                -- raw volts, kept so values can be recomputed
    v_tds         REAL,
    v_turb        REAL,                -- at the ADC pin, i.e. after the divider
    rssi          SMALLINT,
    uptime_s      INTEGER,
    fw_version    TEXT,
    quality_flags TEXT[] NOT NULL DEFAULT '{}',
    UNIQUE (device_id, ts_device)      -- makes retried POSTs harmless
);
CREATE INDEX ON sensor_reading (device_id, ts_device DESC);

CREATE TABLE sensor_event (
    event_id  BIGSERIAL PRIMARY KEY,
    device_id TEXT NOT NULL REFERENCES device(device_id),
    ts_start  TIMESTAMPTZ NOT NULL,
    ts_end    TIMESTAMPTZ,
    kind      TEXT NOT NULL,           -- spike | step | drift | flatline | offline | range
    parameter TEXT,
    score     DOUBLE PRECISION,
    method    TEXT NOT NULL,           -- rule | mad_zscore | isolation_forest
    details   JSONB
);

CREATE TABLE test_event_log (          -- deliberate test events: ground truth for E7
    test_id   BIGSERIAL PRIMARY KEY,
    device_id TEXT NOT NULL REFERENCES device(device_id),
    ts_start  TIMESTAMPTZ NOT NULL,
    ts_end    TIMESTAMPTZ NOT NULL,
    kind      TEXT NOT NULL,           -- salt | acid | base | mud | warm_water | handling
    note      TEXT
);

CREATE TABLE live_prediction (         -- "Predicted"
    reading_id BIGINT PRIMARY KEY REFERENCES sensor_reading(reading_id),
    run_id     BIGINT NOT NULL REFERENCES model_run(run_id),
    pred_class TEXT,
    pred_proba DOUBLE PRECISION,
    ood_flag   BOOLEAN NOT NULL DEFAULT FALSE,  -- input outside the training range
    shap_json  JSONB
);

-- Owner: Member 3 (GIS): same feature columns as station_context.
CREATE TABLE device_spatial_features (
    device_id       TEXT PRIMARY KEY REFERENCES device(device_id) ON DELETE CASCADE,
    utm_epsg        INTEGER NOT NULL CHECK (utm_epsg IN (32643, 32644)),
    district        TEXT,
    nearest_gpi_km  DOUBLE PRECISION CHECK (nearest_gpi_km >= 0),
    lu_urban_500m   DOUBLE PRECISION CHECK (lu_urban_500m BETWEEN 0 AND 1),
    lu_crop_500m    DOUBLE PRECISION CHECK (lu_crop_500m BETWEEN 0 AND 1),
    lu_forest_500m  DOUBLE PRECISION CHECK (lu_forest_500m BETWEEN 0 AND 1),
    lu_water_500m   DOUBLE PRECISION CHECK (lu_water_500m BETWEEN 0 AND 1),
    lu_other_500m   DOUBLE PRECISION CHECK (lu_other_500m BETWEEN 0 AND 1),
    lu_urban_1000m  DOUBLE PRECISION CHECK (lu_urban_1000m BETWEEN 0 AND 1),
    lu_crop_1000m   DOUBLE PRECISION CHECK (lu_crop_1000m BETWEEN 0 AND 1),
    lu_forest_1000m DOUBLE PRECISION CHECK (lu_forest_1000m BETWEEN 0 AND 1),
    lu_water_1000m  DOUBLE PRECISION CHECK (lu_water_1000m BETWEEN 0 AND 1),
    lu_other_1000m  DOUBLE PRECISION CHECK (lu_other_1000m BETWEEN 0 AND 1),
    lu_urban_3000m  DOUBLE PRECISION CHECK (lu_urban_3000m BETWEEN 0 AND 1),
    lu_crop_3000m   DOUBLE PRECISION CHECK (lu_crop_3000m BETWEEN 0 AND 1),
    lu_forest_3000m DOUBLE PRECISION CHECK (lu_forest_3000m BETWEEN 0 AND 1),
    lu_water_3000m  DOUBLE PRECISION CHECK (lu_water_3000m BETWEEN 0 AND 1),
    lu_other_3000m  DOUBLE PRECISION CHECK (lu_other_3000m BETWEEN 0 AND 1)
);

-- Ingestion needs the device to exist. Name, location etc. stay empty until known.
INSERT INTO device (device_id) VALUES ('node-01');

COMMIT;