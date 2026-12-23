-- Adds device_maintenance to a database created before it existed.
-- Same definition as db/schema.sql. Adds one table, changes none.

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
