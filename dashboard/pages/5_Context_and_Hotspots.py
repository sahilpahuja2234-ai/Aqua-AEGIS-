"""Page 5: Context and hotspots — Hotspot layer, buffer summaries, associations."""

from __future__ import annotations

import sys
from pathlib import Path

import streamlit as st

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from dashboard.common import (
    ASSOCIATION,
    DERIVED,
    fetch_context_hotspot_data,
    label_tag,
)

st.set_page_config(page_title="Context & Hotspots · Aqua Aegis", layout="wide")
st.title("Context and hotspots")
st.caption("Do poor-quality stations cluster spatially, and what land-use/source context surrounds them?")

try:
    df = fetch_context_hotspot_data()
except Exception as exc:
    st.error(f"Could not connect to PostgreSQL: {exc}")
    st.stop()

if df.empty:
    st.info("No `station_context` records found. Run `gis/context.py` to populate GIS features.")
    st.stop()

n_stations = len(df)
st.caption(
    f"Showing n = {n_stations} station(s) with GIS context. "
    "Limitation: spatial associations are observational and do not establish causation."
)

# Hotspot table (stations ranked by median WQI)
st.subheader(f"High-WQI stations (potential hotspots) {label_tag(ASSOCIATION)}")
wqi_df = df.dropna(subset=["median_wqi"]).copy()
if wqi_df.empty:
    st.info("No WQI results joined to `station_context` yet.")
else:
    st.caption(f"n = {len(wqi_df)} station(s) with both GIS context and WQI results.")
    st.dataframe(
        wqi_df[
            [
                "station_id",
                "name",
                "district",
                "sample_count",
                "median_wqi",
                "share_poor",
                "nearest_gpi_km",
                "lu_urban_1000m",
                "lu_crop_1000m",
            ]
        ].head(20),
        use_container_width=True,
        hide_index=True,
    )

# Association charts
st.subheader(f"Context vs. Median WQI {label_tag(ASSOCIATION)}")
if not wqi_df.empty:
    c1, c2 = st.columns(2)
    with c1:
        st.markdown(f"**Nearest GPI distance (km) vs. Median WQI** (n = {len(wqi_df)} stations)")
        gpi_plot = wqi_df.dropna(subset=["nearest_gpi_km"])
        if not gpi_plot.empty:
            st.scatter_chart(gpi_plot, x="nearest_gpi_km", y="median_wqi")
        else:
            st.info("No `nearest_gpi_km` values available.")
    with c2:
        st.markdown(f"**Urban share (1 km buffer) vs. Median WQI** (n = {len(wqi_df)} stations)")
        urb_plot = wqi_df.dropna(subset=["lu_urban_1000m"])
        if not urb_plot.empty:
            st.scatter_chart(urb_plot, x="lu_urban_1000m", y="median_wqi")
        else:
            st.info("No `lu_urban_1000m` values available.")

st.subheader(f"Buffer land-use summary (1 km) {label_tag(DERIVED)}")
lu_cols = ["lu_urban_1000m", "lu_crop_1000m", "lu_forest_1000m", "lu_water_1000m"]
avail_lu = [c for c in lu_cols if c in df.columns]
if avail_lu:
    st.caption(f"Mean land-use shares across n = {n_stations} station(s).")
    st.bar_chart(df[avail_lu].mean())
