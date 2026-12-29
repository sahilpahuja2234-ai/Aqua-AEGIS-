"""Page 1: Overview — KPI cards, WQI band distribution, source coverage, node status."""

from __future__ import annotations

import sys
from pathlib import Path

import streamlit as st

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from dashboard.common import (
    DERIVED,
    MEASURED_LAB,
    MEASURED_SENSOR,
    WQI_BAND_ORDER,
    fetch_band_counts,
    fetch_overview_kpis,
    fetch_source_counts,
    label_tag,
    render_labeled_metric,
)

st.set_page_config(page_title="Overview · Aqua Aegis", layout="wide")
st.title("Overview")
st.caption("How severe is water quality overall across the monitored stations?")

try:
    kpis = fetch_overview_kpis()
except Exception as exc:
    st.error(f"Could not connect to PostgreSQL: {exc}")
    st.stop()

# KPI row
c1, c2, c3, c4, c5 = st.columns(5)
render_labeled_metric(
    c1,
    "Stations",
    f"{int(kpis.get('total_stations') or 0):,}",
    MEASURED_LAB,
    help_text=f"{int(kpis.get('mapped_stations') or 0):,} with coordinates",
)
render_labeled_metric(
    c2,
    "Lab samples",
    f"{int(kpis.get('total_samples') or 0):,}",
    MEASURED_LAB,
)
med_wqi = kpis.get("median_wqi")
render_labeled_metric(
    c3,
    "Median WQI",
    f"{med_wqi:.1f}" if med_wqi is not None else "—",
    DERIVED,
)
share_poor = kpis.get("share_poor")
render_labeled_metric(
    c4,
    "Share Poor or worse (WQI > 50)",
    f"{share_poor * 100:.1f}%" if share_poor is not None else "—",
    DERIVED,
)
node_id = kpis.get("node_id")
if node_id:
    status_str = "Online" if kpis.get("node_online") else "Offline"
    render_labeled_metric(c5, f"Node ({node_id})", status_str, MEASURED_SENSOR)
else:
    render_labeled_metric(c5, "Sensor node", "Not registered", MEASURED_SENSOR)

st.divider()

# WQI band distribution
st.subheader(f"WQI band distribution {label_tag(DERIVED)}")
bands_df = fetch_band_counts()
if bands_df.empty:
    st.info("No WQI results found in `wqi_result`. Run the WQI pipeline to populate this chart.")
else:
    bands_df["band"] = bands_df["band"].astype(str)
    order_map = {b: i for i, b in enumerate(WQI_BAND_ORDER)}
    bands_df["_ord"] = bands_df["band"].map(lambda b: order_map.get(b, 99))
    bands_df = bands_df.sort_values("_ord").drop(columns=["_ord"])

    total_n_stations = int(bands_df["station_count"].sum())
    st.caption(f"Station-band pairs shown (sum across bands: n = {total_n_stations} station-band entries).")
    st.bar_chart(bands_df.set_index("band")[["sample_count", "station_count"]])
    st.dataframe(bands_df, use_container_width=True, hide_index=True)

# Data sources
st.subheader(f"Data sources {label_tag(MEASURED_LAB)}")
sources_df = fetch_source_counts()
if sources_df.empty:
    st.info("No lab samples found in `sample`. Run `etl.load` to load CPCB / NWMP data.")
else:
    st.caption(f"Showing {len(sources_df)} data source(s).")
    st.dataframe(sources_df, use_container_width=True, hide_index=True)
