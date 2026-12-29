-- Databases created from the older schema have station_context and device_spatial_features
-- with only the id column, so gis/hotspots.py and dashboard page 5 fail on them.
-- Adds the columns that db/schema.sql now defines. Deletes nothing. Safe to re-run:
--   psql "$DATABASE_URL" -v ON_ERROR_STOP=1 -f db/add_station_context.sql
BEGIN;
DO $$
DECLARE t text; r int; g text;
BEGIN
  FOREACH t IN ARRAY ARRAY['station_context','device_spatial_features'] LOOP
    EXECUTE format('ALTER TABLE %I ADD COLUMN IF NOT EXISTS utm_epsg INTEGER NOT NULL CHECK (utm_epsg IN (32643, 32644))', t);
    EXECUTE format('ALTER TABLE %I ADD COLUMN IF NOT EXISTS district TEXT', t);
    EXECUTE format('ALTER TABLE %I ADD COLUMN IF NOT EXISTS nearest_gpi_km DOUBLE PRECISION CHECK (nearest_gpi_km >= 0)', t);
    FOREACH r IN ARRAY ARRAY[500,1000,3000] LOOP
      FOREACH g IN ARRAY ARRAY['urban','crop','forest','water','other'] LOOP
        EXECUTE format('ALTER TABLE %I ADD COLUMN IF NOT EXISTS %I DOUBLE PRECISION CHECK (%I BETWEEN 0 AND 1)',
                       t, format('lu_%s_%sm', g, r), format('lu_%s_%sm', g, r));
      END LOOP;
    END LOOP;
  END LOOP;
END $$;
COMMIT;