"""Streamlit dashboard entry point.

Owner: Member 4 (hardware/dashboard)
Run:  streamlit run dashboard/app.py          (needs DATABASE_URL, see .env.example)

Streamlit lists every file in dashboard/pages/ in the sidebar. Member 4's
live pages are 7_Live_Monitoring, 8_Sensor_Node and 9_TV_View; the TV view
is meant to run full screen on its own browser, e.g.
    http://<laptop>:8501/TV_View?device=node-01
"""

import streamlit as st

st.set_page_config(page_title="Aqua Aegis", layout="wide")
st.title("Aqua Aegis")
st.markdown(
    "Water-quality assessment from CPCB laboratory data, plus one ESP32 "
    "sensor node.\n\n"
    "- **Live Monitoring**: current node readings, trends, detected events "
    "and the screening prediction.\n"
    "- **Sensor Node**: calibration history, hardware tests H1–H8, "
    "completeness and the bench test log.\n"
    "- **TV View**: large-type display for the tap.")
st.caption("The node does not measure BOD, DO, coliform, nitrate, metals or "
           "microplastics. Its live output is a screening flag, never a WQI, "
           "potability or compliance result.")
