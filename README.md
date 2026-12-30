# Aqua Aegis

Water-quality assessment platform plus one ESP32 sensor node (5th semester B.Tech CSIT minor project).

The node does not measure BOD, DO, coliform, nitrate, metals or microplastics.
Its live output is a screening flag, never a WQI, potability or compliance result.

## Layout

| Path | Contents | Owner |
|---|---|---|
| `db/`, `etl/`, `ingest/`, `sim/`, `tests/` | schema, loading, ingestion, simulator, tests | Member 1: data/DB |
| `ml/`, `workers/inference.py` | WQI scoring, models and live prediction | Member 2: ML |
| `gis/` | spatial context and hotspots | Member 3: GIS |
| `dashboard/`, `firmware/` | Streamlit app and ESP32 sketch | Member 4: hardware/dashboard |
| `aqua/` | shared code (`aqua/wqi.py` is Member 2's) | see each file |
| `workers/monitor.py` | flags and anomaly detection | to be confirmed |

The database schema, the loader, the WQI calculator and the WQI scoring script, with their tests,
are implemented. For setup on a new machine, see `docs/setup.md`.

## Database setup

Needs Python 3.11 and PostgreSQL 15 or newer.

```bash
pip install -r requirements.txt
createdb aqua
export DATABASE_URL=postgresql://USER:PASSWORD@localhost:5432/aqua
python -m pytest tests/test_schema.py -v
psql "$DATABASE_URL" -v ON_ERROR_STOP=1 -f db/schema.sql
```

## Loading the data

Put the raw files in `data/raw/`. Check first (no database is written), then load:

```bash
ARGS=(--stations "data/raw/updated station master.csv"
      --events data/raw/water_quality_events.csv
      --rain data/raw/water_quality_events_with_rainfall.csv
      --nwmp-physico data/raw/nwmp-physicochemical.pdf
      --nwmp-bacterio data/raw/nwmp-bacteriological.pdf)
python -m etl.load "${ARGS[@]}" --dry-run
python -m etl.load "${ARGS[@]}"
python -m pytest tests -v
```

Add `--nwmp-nitrogen data/raw/nwmp-nitrogenindicator.pdf` for the nitrogen PDF (not yet
tried on the real file). The report is written to `data/load_report/`. A database created
before `sample_context` existed first needs `psql "$DATABASE_URL" -f db/add_sample_context.sql`.
File descriptions, limits and open questions: `docs/data_cards.md`.

## Scoring the water quality (WQI)

Needs the data loaded (previous section) and `DATABASE_URL` set. Audit first (read-only), then score:

```bash
python -m aqua.wqi                                                      # weight/limit check, method_version
python -m pytest tests/test_wqi.py tests/test_wqi_pipeline.py -v
python -m ml.wqi_pipeline audit --out data/load_report/wqi_audit.txt
python -m ml.wqi_pipeline write --dry-run                               # counts only
python -m ml.wqi_pipeline write                                         # fills wqi_result; safe to re-run
```

- Method: weighted arithmetic WQI from the 5 Oct report (`aqua/wqi.py`). Nitrate is stored as N and
  converted to NO3 before scoring; DO above 14.6 mg/L is rejected, not scored.
- A sample is scored only if it has pH, DO and BOD plus nitrate or fecal coliform, so the NWMP annual
  rows get no WQI. Coliform sub-index is capped at 1000. Both choices sit next to `DEFAULT_METHOD`.
- Results go to `wqi_result`. Changing a rule changes `method_version`, so old and new results can
  sit side by side. Rows that are not scored are counted in the audit, never dropped silently.

## Land-use features (GIS)

Needs the data loaded and `DATABASE_URL` set (environment or `.env`). Fills `station_context` for
CPCB stations in Madhya Pradesh from ESA WorldCover 10 m 2021 (v200).

```bash
# only needed for databases created from the older schema
psql "$DATABASE_URL" -v ON_ERROR_STOP=1 -f db/add_station_context.sql
python -m pytest tests/test_landcover.py -v
python -m gis.landcover download   # needed tiles only, into data/worldcover/ (large files)
python -m gis.landcover load       # safe to re-run
```

- Shares of urban (class 50), crop (40), forest (10), water (80) and other (all remaining valid
  classes) within 500 m, 1 km and 3 km of each station. No-data pixels are excluded.
- NWMP-only stations are left out. Stations with missing or out-of-box coordinates are printed as
  `SKIPPED`.
- One 2021 snapshot. A circle includes downstream land, so it is not the upstream catchment.
- `load` leaves `nearest_gpi_km` empty and overwrites any value already there.
- Attribution: © ESA WorldCover project / Contains modified Copernicus Sentinel data (2021)
  processed by ESA WorldCover consortium. Licence: CC BY 4.0.

## ML experiments

Needs WQI scores (above). E3 and E4 also need rainfall and the land-use features.

```bash
python -m ml.experiments --experiments E2 E3 E4 --out data/ml_results_landcover --log-db
python -m ml.explain --experiment E4 --log-db      # SHAP (Association, not cause)
```

E4 is compared with E2 on the same rows and station-held-out folds.

## GIS hotspot report

Needs the data loaded and scored (sections above) and `DATABASE_URL` set.

```bash
# only needed for databases created from the older schema
psql "$DATABASE_URL" -v ON_ERROR_STOP=1 -f db/add_station_context.sql
python -m gis.report_outputs      # writes 2 CSV files and 2 figures to data/gis_outputs/
```

- The results are station and district patterns (Association), not causes.
- Distance to industry and district-boundary joins are not computed yet.
- A database without the `device_maintenance` table also needs `db/add_device_maintenance.sql`.
`data/`, `.env` and `secrets.h` are never committed.
