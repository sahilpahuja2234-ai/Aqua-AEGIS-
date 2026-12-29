"""Shared PostgreSQL queries and display-label helpers for Aqua Aegis pages 1–6.

Owner: Member 3 (GIS and dashboard pages).
Reads only from PostgreSQL using DATABASE_URL. Every displayed value carries
one of the five official labels:
  - Measured (lab)
  - Measured (sensor)
  - Derived
  - Predicted
  - Association
"""

from __future__ import annotations

import os
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import pandas as pd
import psycopg

ROOT = Path(__file__).resolve().parents[1]

# Official 5-label contract
MEASURED_LAB = "Measured (lab)"
MEASURED_SENSOR = "Measured (sensor)"
DERIVED = "Derived"
PREDICTED = "Predicted"
ASSOCIATION = "Association"

VALID_LABELS = (
    MEASURED_LAB,
    MEASURED_SENSOR,
    DERIVED,
    PREDICTED,
    ASSOCIATION,
)

WQI_BAND_ORDER = ["Excellent", "Good", "Poor", "Very Poor", "Unfit"]
WQI_BAND_COLORS = {
    "Excellent": "#2ca02c",
    "Good": "#98df8a",
    "Poor": "#ff7f0e",
    "Very Poor": "#d62728",
    "Unfit": "#7f0000",
}


class NoDatabase(RuntimeError):
    """Raised when DATABASE_URL is missing."""


def _load_env_file(env_path: Path) -> None:
    """Load .env using python-dotenv if installed, else a simple fallback."""
    try:
        from dotenv import load_dotenv
        load_dotenv(env_path)
    except ModuleNotFoundError:
        if env_path.exists():
            for line in env_path.read_text(encoding="utf-8").splitlines():
                line = line.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                k, v = line.split("=", 1)
                os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))


def get_database_url() -> str:
    _load_env_file(ROOT / ".env")
    url = os.environ.get("DATABASE_URL")
    if not url:
        raise NoDatabase("DATABASE_URL is not set (copy .env.example to .env)")
    return url


def query_df(sql: str, params: tuple[Any, ...] = ()) -> pd.DataFrame:
    """Execute a read-only SELECT query and return a DataFrame."""
    url = get_database_url()
    with psycopg.connect(url) as conn:
        with conn.cursor() as cur:
            cur.execute(sql, params)
            if cur.description is None:
                return pd.DataFrame()
            cols = [desc.name for desc in cur.description]
            rows = cur.fetchall()
            return pd.DataFrame(rows, columns=cols)


def label_tag(label: str) -> str:
    """Validate and format a label tag for captions/headers."""
    if label not in VALID_LABELS:
        raise ValueError(f"Invalid label {label!r}; expected one of {VALID_LABELS}")
    return f"[{label}]"


def render_labeled_metric(st_col: Any, title: str, value: Any, label: str, help_text: str | None = None) -> None:
    """Render a Streamlit metric with its provenance label in the caption."""
    st_col.metric(title, value, help=help_text)
    st_col.caption(label_tag(label))


# ---------------------------------------------------------------------------
# 1. Overview queries
# ---------------------------------------------------------------------------

def fetch_overview_kpis() -> dict[str, Any]:
    """Return high-level counts, median WQI, poor share, and node status."""
    kpi_df = query_df(
        """
        SELECT
            (SELECT COUNT(*) FROM station) AS total_stations,
            (SELECT COUNT(*) FROM station WHERE lat IS NOT NULL AND lon IS NOT NULL) AS mapped_stations,
            (SELECT COUNT(*) FROM sample) AS total_samples,
            (SELECT COUNT(DISTINCT sample_id) FROM wqi_result) AS wqi_samples,
            (SELECT PERCENTILE_CONT(0.5) WITHIN GROUP (ORDER BY wqi) FROM wqi_result) AS median_wqi,
            (SELECT AVG(CASE WHEN wqi > 50 THEN 1.0 ELSE 0.0 END) FROM wqi_result) AS share_poor
        """
    )
    row = kpi_df.iloc[0].to_dict() if not kpi_df.empty else {}

    node_df = query_df(
        """
        SELECT d.device_id, d.name, sr.ts_device
        FROM device d
        LEFT JOIN LATERAL (
            SELECT ts_device
            FROM sensor_reading
            WHERE device_id = d.device_id
            ORDER BY ts_device DESC
            LIMIT 1
        ) sr ON TRUE
        ORDER BY d.device_id
        LIMIT 1
        """
    )
    if not node_df.empty:
        nrow = node_df.iloc[0]
        ts = nrow["ts_device"]
        online = False
        if pd.notna(ts):
            if ts.tzinfo is None:
                ts = ts.replace(tzinfo=timezone.utc)
            online = (datetime.now(timezone.utc) - ts) <= timedelta(minutes=5)
        row["node_id"] = nrow["device_id"]
        row["node_last_seen"] = ts
        row["node_online"] = online
    else:
        row["node_id"] = None
        row["node_last_seen"] = None
        row["node_online"] = False

    return row


def fetch_band_counts() -> pd.DataFrame:
    """Return sample and station counts per WQI band."""
    return query_df(
        """
        SELECT
            w.band,
            COUNT(*) AS sample_count,
            COUNT(DISTINCT s.station_id) AS station_count
        FROM wqi_result w
        JOIN sample s ON s.sample_id = w.sample_id
        GROUP BY w.band
        """
    )


def fetch_source_counts() -> pd.DataFrame:
    """Return sample and station counts per data source."""
    return query_df(
        """
        SELECT
            source,
            COUNT(*) AS sample_count,
            COUNT(DISTINCT station_id) AS station_count,
            MIN(year) AS min_year,
            MAX(year) AS max_year
        FROM sample
        GROUP BY source
        ORDER BY sample_count DESC
        """
    )


# ---------------------------------------------------------------------------
# 2. Map queries
# ---------------------------------------------------------------------------

def fetch_station_map_data() -> pd.DataFrame:
    """Return stations with coordinates, latest WQI, and latest prediction."""
    return query_df(
        """
        SELECT
            st.station_id,
            st.name,
            st.state,
            st.district,
            st.basin,
            st.lat,
            st.lon,
            w_latest.wqi AS latest_wqi,
            w_latest.band AS latest_band,
            w_latest.sample_date AS latest_date,
            w_latest.year AS latest_year,
            COALESCE(cnt.sample_count, 0) AS sample_count,
            p_latest.pred_class AS latest_pred_class,
            p_latest.pred_proba AS latest_pred_proba
        FROM station st
        LEFT JOIN (
            SELECT station_id, COUNT(*) AS sample_count
            FROM sample
            GROUP BY station_id
        ) cnt ON cnt.station_id = st.station_id
        LEFT JOIN LATERAL (
            SELECT s.sample_date, s.year, w.wqi, w.band
            FROM sample s
            JOIN wqi_result w ON w.sample_id = s.sample_id
            WHERE s.station_id = st.station_id
            ORDER BY s.sample_date DESC NULLS LAST, s.year DESC, s.sample_id DESC
            LIMIT 1
        ) w_latest ON TRUE
        LEFT JOIN LATERAL (
            SELECT sp.pred_class, sp.pred_proba
            FROM sample s
            JOIN station_prediction sp ON sp.sample_id = s.sample_id
            WHERE s.station_id = st.station_id
            ORDER BY s.sample_date DESC NULLS LAST, s.year DESC, sp.run_id DESC
            LIMIT 1
        ) p_latest ON TRUE
        WHERE st.lat IS NOT NULL AND st.lon IS NOT NULL
        ORDER BY st.station_id
        """
    )


def fetch_device_map_data() -> pd.DataFrame:
    """Return sensor node locations and latest reading timestamp."""
    return query_df(
        """
        SELECT
            d.device_id,
            d.name,
            d.location_desc,
            d.water_source_type,
            d.lat,
            d.lon,
            sr.ts_device AS last_seen
        FROM device d
        LEFT JOIN LATERAL (
            SELECT ts_device
            FROM sensor_reading
            WHERE device_id = d.device_id
            ORDER BY ts_device DESC
            LIMIT 1
        ) sr ON TRUE
        WHERE d.lat IS NOT NULL AND d.lon IS NOT NULL
        """
    )


# ---------------------------------------------------------------------------
# 3. Trends queries
# ---------------------------------------------------------------------------

def fetch_trend_filters() -> dict[str, list[Any]]:
    """Return filter options for the Trends page."""
    df = query_df(
        """
        SELECT DISTINCT st.district, s.source, s.year
        FROM sample s
        JOIN station st ON st.station_id = s.station_id
        ORDER BY st.district, s.source, s.year
        """
    )
    stations = query_df(
        "SELECT station_id, name, district FROM station ORDER BY name, station_id"
    )
    return {
        "districts": sorted([d for d in df["district"].dropna().unique()]),
        "sources": sorted([s for s in df["source"].dropna().unique()]),
        "years": sorted([int(y) for y in df["year"].dropna().unique()]),
        "stations": stations,
    }


def fetch_trends(
    district: str | None = None,
    source: str | None = None,
    station_ids: list[str] | None = None,
) -> pd.DataFrame:
    """Fetch sample parameters and WQI for trend charts."""
    clauses = []
    params: list[Any] = []
    if district and district != "All":
        clauses.append("st.district = %s")
        params.append(district)
    if source and source != "All":
        clauses.append("s.source = %s")
        params.append(source)
    if station_ids:
        clauses.append("s.station_id = ANY(%s)")
        params.append(station_ids)

    where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    sql = f"""
        SELECT
            s.sample_id,
            s.station_id,
            st.name AS station_name,
            st.district,
            s.sample_date,
            s.year,
            s.stat,
            s.source,
            s.temp_c,
            s.ph,
            s.ec_us_cm,
            s.do_mg_l,
            s.bod_mg_l,
            s.nitrate_mg_l,
            s.fecal_coliform,
            s.tds_mg_l,
            s.turbidity_ntu,
            w.wqi,
            w.band
        FROM sample s
        JOIN station st ON st.station_id = s.station_id
        LEFT JOIN wqi_result w ON w.sample_id = s.sample_id
        {where_sql}
        ORDER BY COALESCE(s.sample_date, make_date(s.year, 1, 1)), s.station_id
    """
    return query_df(sql, tuple(params))


# ---------------------------------------------------------------------------
# 4. Station drill-down queries
# ---------------------------------------------------------------------------

def fetch_station_list() -> pd.DataFrame:
    """Return all stations for selection."""
    return query_df(
        """
        SELECT station_id, name, state, district, basin, lat, lon
        FROM station
        ORDER BY name, station_id
        """
    )


def fetch_station_context(station_id: str) -> pd.DataFrame:
    """Return GIS context for one station."""
    return query_df(
        "SELECT * FROM station_context WHERE station_id = %s",
        (station_id,),
    )


def fetch_station_samples(station_id: str) -> pd.DataFrame:
    """Return all lab samples, WQI results, and rainfall context for one station."""
    return query_df(
        """
        SELECT
            s.sample_id,
            s.sample_date,
            s.year,
            s.stat,
            s.source,
            s.temp_c,
            s.ph,
            s.ec_us_cm,
            s.do_mg_l,
            s.bod_mg_l,
            s.nitrate_mg_l,
            s.fecal_coliform,
            s.tds_mg_l,
            s.turbidity_ntu,
            w.wqi,
            w.band,
            w.params_used,
            w.method_version,
            sc.rain_7d,
            sc.rain_30d,
            sc.rain_90d
        FROM sample s
        LEFT JOIN wqi_result w ON w.sample_id = s.sample_id
        LEFT JOIN sample_context sc ON sc.sample_id = s.sample_id
        WHERE s.station_id = %s
        ORDER BY s.sample_date DESC NULLS LAST, s.year DESC, s.sample_id DESC
        """,
        (station_id,),
    )


# ---------------------------------------------------------------------------
# 5. Context and hotspots queries
# ---------------------------------------------------------------------------

def fetch_context_hotspot_data() -> pd.DataFrame:
    """Return station-level GIS context joined with aggregated WQI."""
    return query_df(
        """
        SELECT
            st.station_id,
            st.name,
            st.district,
            st.basin,
            st.lat,
            st.lon,
            sc.utm_epsg,
            sc.nearest_gpi_km,
            sc.lu_urban_500m,
            sc.lu_crop_500m,
            sc.lu_forest_500m,
            sc.lu_water_500m,
            sc.lu_urban_1000m,
            sc.lu_crop_1000m,
            sc.lu_forest_1000m,
            sc.lu_urban_3000m,
            sc.lu_crop_3000m,
            sc.lu_forest_3000m,
            agg.sample_count,
            agg.median_wqi,
            agg.share_poor
        FROM station st
        JOIN station_context sc ON sc.station_id = st.station_id
        LEFT JOIN (
            SELECT
                s.station_id,
                COUNT(*) AS sample_count,
                PERCENTILE_CONT(0.5) WITHIN GROUP (ORDER BY w.wqi) AS median_wqi,
                AVG(CASE WHEN w.wqi > 50 THEN 1.0 ELSE 0.0 END) AS share_poor
            FROM sample s
            JOIN wqi_result w ON w.sample_id = s.sample_id
            GROUP BY s.station_id
        ) agg ON agg.station_id = st.station_id
        ORDER BY agg.median_wqi DESC NULLS LAST
        """
    )


# ---------------------------------------------------------------------------
# 6. Model and SHAP queries
# ---------------------------------------------------------------------------

def fetch_model_runs() -> pd.DataFrame:
    """Return all logged ML model runs."""
    return query_df(
        """
        SELECT run_id, experiment, feature_set, split_scheme, metrics_json, model_path, created_at
        FROM model_run
        ORDER BY created_at DESC, run_id DESC
        """
    )


def fetch_station_predictions(run_id: int) -> pd.DataFrame:
    """Return predictions and SHAP values for a given model run."""
    return query_df(
        """
        SELECT
            sp.sample_id,
            sp.run_id,
            sp.pred_class,
            sp.pred_proba,
            sp.shap_json,
            s.station_id,
            st.name AS station_name,
            st.district,
            s.sample_date,
            s.year,
            w.wqi AS actual_wqi,
            w.band AS actual_band
        FROM station_prediction sp
        JOIN sample s ON s.sample_id = sp.sample_id
        JOIN station st ON st.station_id = s.station_id
        LEFT JOIN wqi_result w ON w.sample_id = s.sample_id
        WHERE sp.run_id = %s
        ORDER BY s.sample_date DESC NULLS LAST, s.year DESC, sp.sample_id DESC
        """,
        (run_id,),
    )
