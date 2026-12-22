"""Live Monitoring page (prompt 4D; report section V-K).

Refreshes every 15 s with st.fragment. Shows: status strip (online or
offline, calibration state per sensor, maintenance, 24 h completeness),
current values against their limits, the screening prediction with its
out-of-range badge and SHAP bars, 24 h and 7-day trends with detected events
shaded, the event table and CSV export. Every value carries its label.
"""

import html
import json
import sys
from datetime import timedelta
from pathlib import Path

import altair as alt
import pandas as pd
import streamlit as st

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from aqua import sensor_math as sm  # noqa: E402
from dashboard import live_common as lc  # noqa: E402

st.set_page_config(page_title="Live Monitoring", layout="wide")
st.markdown(lc.LIVE_CSS, unsafe_allow_html=True)
st.title("Live Monitoring")
st.caption(f"{lc.SCREENING_LINE}. The node measures temperature, pH, "
           "conductivity and a turbidity index. It does not measure BOD, DO, "
           "coliform, nitrate, metals or microplastics, which carry most of "
           "the WQI weight, so nothing on this page is a WQI.")

try:
    devs = lc.devices()
except lc.NoDatabase as e:
    st.error(str(e))
    st.stop()
except Exception as e:
    st.error(f"Database not reachable: {type(e).__name__}: {e}")
    st.stop()

if devs.empty:
    st.info("No sensor device is registered in the database yet.")
    st.stop()
ids = list(devs["device_id"])
default = ids.index(lc.DEFAULT_DEVICE) if lc.DEFAULT_DEVICE in ids else 0
device_id = st.sidebar.selectbox("Device", ids, index=default)

PARAMS = [  # column, axis title, label
    ("temp_c", "Temperature (°C)", lc.MEASURED_SENSOR),
    ("ph", "pH", lc.MEASURED_SENSOR),
    ("ec_us_cm_25c", "EC at 25 °C (µS/cm)", lc.MEASURED_SENSOR),
    ("turbidity_index", "Turbidity index (%)", lc.DERIVED),
]


def trend_chart(df: pd.DataFrame, ev: pd.DataFrame, col: str, title: str,
                label: str, start, end) -> alt.Chart | None:
    data = df[["ts", col]].dropna()
    if data.empty:
        return None
    base = alt.Chart(data).mark_line(color="#2a6f97").encode(
        x=alt.X("ts:T", title=None, scale=alt.Scale(domain=[start, end])),
        y=alt.Y(f"{col}:Q", title=title, scale=alt.Scale(zero=False)),
        tooltip=[alt.Tooltip("ts:T", title="time"),
                 alt.Tooltip(f"{col}:Q", title=title, format=".2f")])
    layers = [base]
    if not ev.empty:
        shade = ev.assign(end_ts=ev["end_ts"].fillna(ev["start_ts"]
                                                    + pd.Timedelta(minutes=1)))
        layers.insert(0, alt.Chart(shade).mark_rect(color="#b5651d", opacity=0.18)
                      .encode(x="start_ts:T", x2="end_ts:T",
                              tooltip=["kind", "parameter", "method"]))
    return alt.layer(*layers).properties(height=170, title=f"{title} · {label}")


@st.fragment(run_every=lc.REFRESH_SECONDS)
def live():
    now = lc.now_utc()
    latest = lc.latest_reading(device_id)
    week = lc.readings(device_id, now - timedelta(days=7))
    cal = lc.calibrations(device_id)
    v_clear = lc.latest_v_clear(device_id)
    maintenance = lc.maintenance_on(device_id)

    # ---- status strip ------------------------------------------------------
    stale = lc.is_stale(latest, now)
    age = lc.fmt_age(lc.age_of(latest["ts"], now)) if latest else "no reading yet"
    day = week[pd.to_datetime(week["ts"], utc=True) >= now - timedelta(days=1)] \
        if not week.empty else week
    n_minutes = int(pd.to_datetime(day["ts"], utc=True).dt.floor("min")
                    .nunique()) if not day.empty else 0
    states = lc.calibration_state(cal, now)
    pct = 100 * min(n_minutes, 1440) / 1440
    cal_lines = "<br>".join(f"{html.escape(k)}: {html.escape(v)}"
                            for k, v in states.items())
    cells = [
        ("Connection", "OFFLINE" if stale else "Online", f"last reading {age}"),
        ("Calibration", "", cal_lines),
        ("Maintenance mode", "ON" if maintenance else "off", "mutes alerts"),
        ("Completeness, 24 h", f"{pct:.1f}%", f"{n_minutes} of 1,440 readings"),
        ("DO probe", "Not fitted", "cut from sprint scope"),
    ]
    st.markdown('<div class="strip">' + "".join(
        f'<div class="cell"><div class="k">{html.escape(k)}</div>'
        f'<div class="v">{html.escape(v)}</div><div class="n">'
        f'{n if k == "Calibration" else html.escape(n)}</div></div>'
        for k, v, n in cells) + "</div>", unsafe_allow_html=True)

    # ---- current values ----------------------------------------------------
    tiles, grey = lc.build_tiles(latest, week, now, v_clear, maintenance)
    if grey:
        st.markdown(f'<div class="banner grey">{html.escape(grey)}</div>',
                    unsafe_allow_html=True)
    st.markdown(lc.tiles_html(tiles, "tiles"), unsafe_allow_html=True)
    if latest is not None and lc.is_synthetic(latest.get("fw")):
        st.markdown('<div class="banner warn">Synthetic data: the latest reading '
                    f"comes from the simulator (fw {html.escape(str(latest['fw']))}), "
                    "not from the sensor node.</div>", unsafe_allow_html=True)
    if latest is not None and latest.get("ec_us_cm_25c") is not None \
            and not pd.isna(latest.get("ec_us_cm_25c")):
        tds = sm.tds_derived(float(latest["ec_us_cm_25c"]))
        st.caption(f"Derived TDS ≈ {tds:.0f} mg/L (k_e = 0.5; indicative only, "
                   "never used to judge the 500 mg/L limit). · Derived")
    if latest is not None and bool(latest.get("range_flag")):
        st.markdown('<div class="banner warn">Range flag on the latest reading: '
                    "a value is outside the sensor's physical range.</div>",
                    unsafe_allow_html=True)

    # ---- screening prediction ---------------------------------------------
    st.subheader("Screening prediction")
    pred = lc.latest_prediction(device_id)
    if pred is None:
        st.info("No live prediction in the database yet "
                "(workers/inference.py writes live_prediction).")
    elif bool(pred.get("ood_flag")):
        st.markdown('<div class="banner grey">Input outside the model\'s '
                    "experience: prediction greyed out, no class shown.</div>",
                    unsafe_allow_html=True)
    else:
        proba = pred.get("pred_proba")
        proba_txt = "" if proba is None or pd.isna(proba) else f" (p = {proba:.2f})"
        st.markdown(
            f"**Screening flag: {html.escape(str(pred['pred_class']))}**"
            f"{proba_txt} · {lc.PREDICTED} · model run {pred.get('run_id')} · "
            f"15-min window ending {lc.fmt_local(pred['window_end'])}")
        st.caption("A flag for laboratory follow-up, not a WQI, potability or "
                   "compliance result. Trained on CPCB river stations.")
        shap = pred.get("shap_json")
        if isinstance(shap, str):
            shap = json.loads(shap)
        if isinstance(shap, dict) and shap:
            sdf = pd.DataFrame({"feature": list(shap),
                                "shap": [float(v) for v in shap.values()]})
            st.altair_chart(
                alt.Chart(sdf).mark_bar().encode(
                    x=alt.X("shap:Q", title="SHAP value"),
                    y=alt.Y("feature:N", sort="-x", title=None),
                    color=alt.condition("datum.shap > 0", alt.value("#b5651d"),
                                        alt.value("#2a6f97")))
                .properties(height=140, title=f"Feature contributions · {lc.ASSOCIATION}"),
                width="stretch")
            st.caption(f"{lc.ASSOCIATION}: SHAP shows how the model used "
                       "each input for this window, not what causes the "
                       "water quality.")

    # ---- trends ------------------------------------------------------------
    st.subheader("Trends")
    ev7 = lc.events(device_id, now - timedelta(days=7))
    clean = week[~week["fault_flag"].astype(bool)].copy() if not week.empty else week
    if not clean.empty:
        clean["ts"] = pd.to_datetime(clean["ts"], utc=True)
        clean["turbidity_index"] = [
            sm.turbidity_index(float(v), v_clear) if v_clear and v is not None
            and not pd.isna(v) else None for v in clean["v_turb"]]
    tabs = st.tabs(["24 hours", "7 days"])
    for tab, span in zip(tabs, [timedelta(days=1), timedelta(days=7)]):
        with tab:
            start = now - span
            if clean.empty:
                st.info("No readings in this period.")
                continue
            part = clean[clean["ts"] >= start]
            if span > timedelta(days=1) and len(part) > 2000:
                # 7-day view: 15-minute medians keep the chart light.
                part = (part.set_index("ts")[[p[0] for p in PARAMS]]
                        .resample("15min").median().reset_index())
            ev = ev7[pd.to_datetime(ev7["start_ts"], utc=True) >= start] \
                if not ev7.empty else ev7
            if not ev.empty:
                ev = ev.assign(start_ts=pd.to_datetime(ev["start_ts"], utc=True),
                               end_ts=pd.to_datetime(ev["end_ts"], utc=True))
            charts = [trend_chart(part, ev, c, t, lbl, start, now)
                      for c, t, lbl in PARAMS]
            charts = [c for c in charts if c is not None]
            if charts:
                st.altair_chart(alt.vconcat(*charts), width="stretch")
            if v_clear is None:
                st.caption("Turbidity index needs an accepted turbidity "
                           "calibration (clear-water voltage).")
            st.caption("Shaded bands: detected events (sensor_event). "
                       f"{len(part)} points. Fault-flagged readings are left out.")

    # ---- events ------------------------------------------------------------
    st.subheader("Detected events, last 7 days")
    if ev7.empty:
        st.info("No events detected in the last 7 days (or workers/monitor.py "
                "is not running).")
    else:
        show = ev7.copy()
        show["start"] = show["start_ts"].map(lc.fmt_local)
        show["end"] = show["end_ts"].map(lc.fmt_local)
        show["score"] = show["score"].map(
            lambda v: "" if v is None or pd.isna(v) else f"{float(v):.2f}")
        show["alert"] = show["suppressed"].map(
            lambda x: "muted (maintenance)" if x else "raised")
        st.dataframe(show[["start", "end", "kind", "parameter", "method",
                           "score", "alert"]], hide_index=True, width="stretch")
        st.caption(f"{len(ev7)} event(s). Events are screening signals "
                   "(something changed), never a water-quality verdict.")

    # ---- export ------------------------------------------------------------
    if not week.empty:
        st.download_button("Download last 7 days (CSV)",
                           week.to_csv(index=False).encode(),
                           file_name=f"{device_id}_last7days.csv",
                           mime="text/csv")


live()

# Regional context from the GIS work (Member 3, device_spatial_features).
with st.expander("Regional context of this device"):
    try:
        if lc.table_exists("device_spatial_features"):
            ctx = lc.query("SELECT * FROM device_spatial_features WHERE "
                           "device_id = %s", (device_id,))
            if ctx.empty:
                st.info("No spatial features stored for this device yet.")
            else:
                st.dataframe(ctx.T.rename(columns={0: "value"}),
                             width="stretch")
                st.caption(f"{lc.DERIVED} (distances, land-use shares).")
        else:
            st.info("device_spatial_features table not found (prompt 3B).")
    except Exception as e:
        st.warning(f"Could not read regional context: {e}")
