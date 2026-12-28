"""Page 4: Station drill-down — Lab values, WQI breakdown, GIS context, rainfall."""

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
    fetch_station_context,
    fetch_station_list,
    fetch_station_samples,
    label_tag,
    render_labeled_metric,
)

st.set_page_config(page_title="Station drill-down · Aqua Aegis", layout="wide")
st.title("Station drill-down")
st.caption("What is wrong at a specific station, and what surrounds it?")

try:
    stations_df = fetch_station_list()
except Exception as exc:
    st.error(f"Could not connect to PostgreSQL: {exc}")
    st.stop()

if stations_df.empty:
    st.info("No stations found in PostgreSQL.")
    st.stop()

stations_df["label"] = stations_df["station_id"] + " — " + stations_df["name"].fillna("")
selected_label = st.selectbox("Select station", stations_df["label"].tolist())
station_row = stations_df[stations_df["label"] == selected_label].iloc[0]
station_id = station_row["station_id"]

st.markdown(
    f"**District:** {station_row['district'] or '—'} · "
    f"**State:** {station_row['state'] or '—'} · "
    f"**Basin:** {station_row['basin'] or '—'} · "
    f"**Coords:** ({station_row['lat']}, {station_row['lon']})"
)

samples_df = fetch_station_samples(station_id)
ctx_df = fetch_station_context(station_id)

# Latest WQI & parameters
st.subheader(f"Latest observation & WQI {label_tag(MEASURED_LAB)} / {label_tag(DERIVED)}")
if samples_df.empty:
    st.info("No lab samples recorded for this station.")
else:
    latest = samples_df.iloc[0]
    c1, c2, c3, c4 = st.columns(4)
    wqi_val = latest["wqi"]
    render_labeled_metric(c1, "Latest WQI", f"{wqi_val:.1f}" if wqi_val is not None else "—", DERIVED)
    render_labeled_metric(c2, "WQI Band", str(latest["band"] or "—"), DERIVED)
    render_labeled_metric(c3, "BOD (mg/L)", f"{latest['bod_mg_l']:.2f}" if latest["bod_mg_l"] is not None else "—", MEASURED_LAB)
    render_labeled_metric(c4, "DO (mg/L)", f"{latest['do_mg_l']:.2f}" if latest["do_mg_l"] is not None else "—", MEASURED_LAB)

    c5, c6, c7, c8 = st.columns(4)
    render_labeled_metric(c5, "pH", f"{latest['ph']:.2f}" if latest["ph"] is not None else "—", MEASURED_LAB)
    render_labeled_metric(c6, "Nitrate (mg/L)", f"{latest['nitrate_mg_l']:.2f}" if latest["nitrate_mg_l"] is not None else "—", MEASURED_LAB)
    render_labeled_metric(c7, "TDS (mg/L)", f"{latest['tds_mg_l']:.1f}" if latest["tds_mg_l"] is not None else "—", MEASURED_LAB)
    render_labeled_metric(
        c8,
        "Rain 30d (mm)",
        f"{latest['rain_30d']:.1f}" if latest["rain_30d"] is not None else "—",
        DERIVED,
    )

    st.caption(f"Showing {len(samples_df)} sample(s) for station `{station_id}`.")
    st.dataframe(samples_df, use_container_width=True, hide_index=True)

# GIS Context
st.subheader(f"GIS context: nearby industry & land-use shares {label_tag(DERIVED)}")
if ctx_df.empty:
    st.info("No `station_context` row found for this station. Run `gis/context.py` to populate GIS features.")
else:
    ctx = ctx_df.iloc[0]
    g1, g2, g3, g4 = st.columns(4)
    gpi_km = ctx["nearest_gpi_km"]
    render_labeled_metric(g1, "Nearest GPI (km)", f"{gpi_km:.2f}" if gpi_km is not None else "—", DERIVED)
    render_labeled_metric(g2, "Urban (1 km)", f"{(ctx['lu_urban_1000m'] or 0) * 100:.1f}%", DERIVED)
    render_labeled_metric(g3, "Cropland (1 km)", f"{(ctx['lu_crop_1000m'] or 0) * 100:.1f}%", DERIVED)
    render_labeled_metric(g4, "Forest (1 km)", f"{(ctx['lu_forest_1000m'] or 0) * 100:.1f}%", DERIVED)
