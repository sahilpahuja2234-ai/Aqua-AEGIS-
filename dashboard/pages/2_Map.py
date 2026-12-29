"""Page 2: Map — Stations coloured by WQI class or model risk, plus sensor node."""

from __future__ import annotations

import sys
from pathlib import Path

import streamlit as st

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from dashboard.common import (
    DERIVED,
    MEASURED_SENSOR,
    PREDICTED,
    WQI_BAND_COLORS,
    fetch_device_map_data,
    fetch_station_map_data,
    label_tag,
)

st.set_page_config(page_title="Map · Aqua Aegis", layout="wide")
st.title("Map")
st.caption("Where are the monitoring stations and the live sensor node?")

try:
    stations_df = fetch_station_map_data()
    devices_df = fetch_device_map_data()
except Exception as exc:
    st.error(f"Could not connect to PostgreSQL: {exc}")
    st.stop()

if stations_df.empty and devices_df.empty:
    st.info("No stations or devices with coordinates found in PostgreSQL.")
    st.stop()

color_mode = st.radio(
    "Colour stations by",
    ["Latest WQI band", "Latest model risk (predicted class)"],
    horizontal=True,
)
active_label = DERIVED if color_mode == "Latest WQI band" else PREDICTED
st.caption(f"Station layer: {label_tag(active_label)} · Node marker: {label_tag(MEASURED_SENSOR)}")

if not stations_df.empty:
    st.caption(f"Showing n = {len(stations_df)} mapped stations.")
    map_df = stations_df[["lat", "lon", "station_id", "name", "district", "latest_wqi", "latest_band", "latest_pred_class"]].copy()
    if color_mode == "Latest WQI band":
        map_df["color"] = map_df["latest_band"].map(lambda b: WQI_BAND_COLORS.get(b, "#888888"))
    else:
        # class names are the ones ml/ writes; a station with no prediction is grey, not green
        map_df["color"] = map_df["latest_pred_class"].map(
            {"Poor-or-worse": "#d62728", "Acceptable": "#2ca02c"}
        ).fillna("#888888")
    st.map(map_df, latitude="lat", longitude="lon", color="color")
    st.dataframe(
        stations_df[
            ["station_id", "name", "district", "basin", "sample_count", "latest_wqi", "latest_band", "latest_pred_class"]
        ],
        use_container_width=True,
        hide_index=True,
    )
else:
    st.info("No mapped CPCB stations found (`station.lat`, `station.lon` are empty).")

st.subheader(f"Sensor node location {label_tag(MEASURED_SENSOR)}")
if devices_df.empty:
    st.info("No sensor node with coordinates registered in `device`.")
else:
    st.dataframe(devices_df, use_container_width=True, hide_index=True)