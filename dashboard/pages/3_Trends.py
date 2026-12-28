"""Page 3: Trends — Parameters by station, district, source, and period."""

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
    fetch_trend_filters,
    fetch_trends,
    label_tag,
)

st.set_page_config(page_title="Trends · Aqua Aegis", layout="wide")
st.title("Trends")
st.caption("What is changing across stations, districts, and time?")

try:
    filters = fetch_trend_filters()
except Exception as exc:
    st.error(f"Could not connect to PostgreSQL: {exc}")
    st.stop()

if filters["stations"].empty:
    st.info("No stations or samples found in PostgreSQL.")
    st.stop()

c1, c2, c3 = st.columns(3)
district = c1.selectbox("District", ["All"] + filters["districts"])
source = c2.selectbox("Source", ["All"] + filters["sources"])

param_options = {
    "WQI": ("wqi", DERIVED),
    "Temperature (°C)": ("temp_c", MEASURED_LAB),
    "pH": ("ph", MEASURED_LAB),
    "EC (µS/cm)": ("ec_us_cm", MEASURED_LAB),
    "DO (mg/L)": ("do_mg_l", MEASURED_LAB),
    "BOD (mg/L)": ("bod_mg_l", MEASURED_LAB),
    "Nitrate (mg/L)": ("nitrate_mg_l", MEASURED_LAB),
    "Fecal Coliform": ("fecal_coliform", MEASURED_LAB),
    "TDS (mg/L)": ("tds_mg_l", MEASURED_LAB),
    "Turbidity (NTU)": ("turbidity_ntu", MEASURED_LAB),
}
param_label = c3.selectbox("Parameter", list(param_options.keys()))
param_col, param_prov = param_options[param_label]

df = fetch_trends(district=district, source=source)
if df.empty or df[param_col].dropna().empty:
    st.info(f"No non-null `{param_col}` records for the selected filters.")
    st.stop()

df["time_key"] = df["sample_date"].fillna(df["year"].astype(str) + "-01-01")
n_stations = df["station_id"].nunique()
n_rows = df[param_col].notna().sum()

st.subheader(f"{param_label} over time {label_tag(param_prov)}")
st.caption(f"n = {n_stations} station(s), {n_rows} observation(s).")

pivoted = df.pivot_table(index="time_key", columns="station_name", values=param_col, aggfunc="mean")
st.line_chart(pivoted)

with st.expander("Underlying records"):
    st.dataframe(
        df[["station_id", "station_name", "district", "sample_date", "year", "stat", "source", param_col]],
        use_container_width=True,
        hide_index=True,
    )
