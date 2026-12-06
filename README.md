# Aqua Aegis

Water-quality assessment platform plus one ESP32 sensor node (5th semester B.Tech CSIT minor project).

The node does not measure BOD, DO, coliform, nitrate, metals or microplastics.
Its live output is a screening flag, never a WQI, potability or compliance result.

## Layout

| Path | Contents | Owner |
|---|---|---|
| `db/`, `etl/`, `ingest/`, `sim/`, `tests/` | schema, loading, ingestion, simulator, tests | Member 1: data/DB |
| `ml/`, `workers/inference.py` | models and live prediction | Member 2: ML |
| `gis/` | spatial context and hotspots | Member 3: GIS |
| `dashboard/`, `firmware/` | Streamlit app and ESP32 sketch | Member 4: hardware/dashboard |
| `aqua/` | shared code | see each file |
| `workers/monitor.py` | flags and anomaly detection | to be confirmed |

The database schema, the loader and their tests are implemented; other modules are placeholders.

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

`data/`, `.env` and `secrets.h` are never committed.
