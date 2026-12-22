-- PROPOSAL by Member 4 (prompt 4E): a home for the H1-H8 results.
-- db/schema.sql (Member 1) has no table for them. This file ADDS one table
-- and changes none. Until Member 1 adds it to db/schema.sql, create it with:
--   psql "$DATABASE_URL" -v ON_ERROR_STOP=1 -f docs/member4/hardware_test_table.sql
-- Without it, python -m aqua.hwtests --out FILE still writes the results to
-- FILE, and the Sensor Node page shows every test as Pending.
-- Safe to re-run.
CREATE TABLE IF NOT EXISTS hardware_test (
    result_id    BIGSERIAL PRIMARY KEY,
    device_id    TEXT NOT NULL REFERENCES device(device_id),
    test_code    TEXT NOT NULL CHECK (test_code ~ '^H[1-8]$'),
    run_at       TIMESTAMPTZ NOT NULL DEFAULT now(),
    description  TEXT,
    target       TEXT,
    measured     TEXT,
    n            INTEGER,
    passed       BOOLEAN,          -- NULL = not run / not decided
    metrics      JSONB,
    notes        TEXT
);
CREATE INDEX IF NOT EXISTS hardware_test_latest
    ON hardware_test (device_id, test_code, run_at DESC);
