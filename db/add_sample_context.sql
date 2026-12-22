-- Adds sample_context to a database created before it existed (see README, "Loading the data").
-- Same definition as db/schema.sql. Adds one table, changes none. Safe to re-run:
--   psql "$DATABASE_URL" -v ON_ERROR_STOP=1 -f db/add_sample_context.sql

-- "Derived": rainfall totals before the sample date, from gridded rainfall.
-- TODO: confirm unit (assumed mm), gridded product, and whether the sample day is included.
CREATE TABLE IF NOT EXISTS sample_context (
    sample_id BIGINT PRIMARY KEY REFERENCES sample(sample_id) ON DELETE CASCADE,
    rain_7d   DOUBLE PRECISION CHECK (rain_7d >= 0),
    rain_30d  DOUBLE PRECISION CHECK (rain_30d >= 0),
    rain_90d  DOUBLE PRECISION CHECK (rain_90d >= 0)
);
