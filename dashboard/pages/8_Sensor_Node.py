"""Sensor Node page (prompt 4D; report section V-K).

Device registry, maintenance mode, calibration history, results of tests
H1-H8 (measured beside target), completeness and gaps, drift checks, and
the bench test and handling log, so a viewer can decide for themselves
whether the sensor data deserve trust.

The only write on this page is the maintenance-mode switch, which the
report specifies as "a button or a dashboard toggle" that mutes alerts. It
uses the device_maintenance interface written in db/schema.sql.
"""

import sys
from datetime import timedelta
from pathlib import Path

import pandas as pd
import streamlit as st

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from dashboard import live_common as lc  # noqa: E402

st.set_page_config(page_title="Sensor Node", layout="wide")
st.title("Sensor Node")
st.caption(f"{lc.SCREENING_LINE}. All values here are {lc.MEASURED_SENSOR} "
           f"or {lc.DERIVED} from the node and its bench tests.")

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
now = lc.now_utc()

# ---- registry and maintenance ---------------------------------------------
st.subheader("Device registry")
st.dataframe(devs, hide_index=True, width="stretch")


def _set_maintenance():
    lc.set_maintenance(device_id, bool(st.session_state["maint"]),
                       note="dashboard toggle")


st.toggle("Maintenance mode (mutes alerts while probes are handled)",
          value=lc.maintenance_on(device_id), key="maint",
          on_change=_set_maintenance)
st.caption("Turn this on before lifting, cleaning or recalibrating probes and "
           "off again afterwards. workers/monitor.py reads device_maintenance "
           "and records events in this window without raising an alert.")

# ---- calibration history --------------------------------------------------
st.subheader("Calibration history")
cal = lc.calibrations(device_id)
states = lc.calibration_state(cal, now)
st.markdown("  \n".join(f"**{name}**: {state}" for name, state in states.items()))
if cal.empty:
    st.info("No calibration stored yet. Run python -m aqua.calibration run "
            "<bench sheet> after the bench session (prompt 4C).")
else:
    show = cal.copy()
    show["when"] = show["performed_at"].map(lc.fmt_local)
    show["valid until"] = show["valid_until"].map(lc.fmt_local)
    show["coefficients"] = show["coeffs_json"].map(
        lambda c: ", ".join(f"{k}={v:.5g}" for k, v in (c or {}).items()
                            if isinstance(v, (int, float))
                            and not isinstance(v, bool)))

    def _metric_text(c):
        m = (c or {}).get("checks") or {}
        keys = [k for k in ("n", "bias", "mae", "rmse", "max_abs_error") if k in m]
        return ", ".join(f"{k}={m[k]:.3g}" if isinstance(m[k], float)
                         else f"{k}={m[k]}" for k in keys)

    show["error vs reference"] = show["coeffs_json"].map(_metric_text)
    show["n points"] = show["points_json"].map(lambda r: len(r or []))
    st.dataframe(show[["when", "parameter", "coefficients", "error vs reference",
                       "n points", "valid until", "performed_by"]],
                 hide_index=True, width="stretch")
    st.caption("Only accepted calibrations are stored here. Raw points are kept "
               "with each, so any value can be recomputed. EC error is in % of "
               "reading. Rejected runs are in the local log "
               "(data/calibration_log/).")

# ---- H1-H8 ----------------------------------------------------------------
st.subheader("Hardware tests H1–H8")
results = pd.DataFrame()
if lc.table_exists("hardware_test"):
    results = lc.query("SELECT DISTINCT ON (test_code) * FROM hardware_test "
                       "WHERE device_id = %s ORDER BY test_code, run_at DESC",
                       (device_id,))
rows = []
for code, desc, target in lc.H_TESTS:
    r = results[results["test_code"] == code] if not results.empty else results
    if r.empty:
        result = "Not run" if code == "H8" else "Pending"
        rows.append({"ID": code, "Test": desc, "Target": target,
                     "Measured": "-", "n": None, "Result": result, "Run": "-"})
        continue
    r = r.iloc[0]
    result = {True: "PASS", False: "FAIL"}.get(
        r["passed"], "Not run" if code == "H8" else "Not decided")
    rows.append({"ID": code, "Test": desc, "Target": r["target"] or target,
                 "Measured": r["measured"] or "-",
                 "n": None if pd.isna(r["n"]) else int(r["n"]),
                 "Result": result, "Run": lc.fmt_local(r["run_at"])})
st.dataframe(pd.DataFrame(rows)[["ID", "Target", "Measured", "Result", "n",
                                 "Run", "Test"]],
             hide_index=True, width="stretch")
if results.empty:
    st.caption("No measured results yet: run python -m aqua.hwtests after the "
               "bench tests (prompt 4E). Shortened tests: H6 over 3 days, not "
               "7; H8 not run because the DO probe is cut.")

# ---- completeness and gaps ------------------------------------------------
st.subheader("Completeness, last 7 days")
week = lc.readings(device_id, now - timedelta(days=7))
comp = lc.completeness(week, now - timedelta(days=7), now)
if comp.empty:
    st.info("No readings in the last 7 days.")
else:
    st.dataframe(comp, hide_index=True, width="stretch")
    st.caption("Expected: one reading per minute (1,440 per full day). The "
               "first and last day are partial.")
    gp = lc.gaps(week, now)
    st.markdown(f"**Gaps longer than 5 minutes: {len(gp)}**")
    if not gp.empty:
        st.dataframe(gp, hide_index=True, width="stretch")
        st.caption("H6 needs a cause for every gap: write it in the notes of "
                   "the H6 result (python -m aqua.hwtests --h6-notes ...).")

# ---- drift ----------------------------------------------------------------
st.subheader("Drift checks")
drift = lc.calibration_log(device_id, kind="drift_check")
if not drift:
    st.info("No drift check in the local log (data/calibration_log/). Read the "
            "standards again after the soak and add drift_pre / drift_post rows "
            "to the bench sheet.")
else:
    items = []
    for d in drift:
        for step in (d.get("metrics") or {}).get("steps", []):
            items.append({"sensor": d["sensor"],
                          "checked": lc.fmt_local(pd.Timestamp(d["calibrated_at"])),
                          "step": step.get("step"), "pre": step.get("pre"),
                          "post": step.get("post"), "change": step.get("change"),
                          "raw change": step.get("raw_change"),
                          "days": step.get("days_between")})
    st.dataframe(pd.DataFrame(items), hide_index=True, width="stretch")
    st.caption("Drift is reported, never corrected (report V-H).")

# ---- bench log ------------------------------------------------------------
st.subheader("Bench test and handling log")
if lc.table_exists("test_event_log"):
    log = lc.query("SELECT test_id, kind, ts_start, ts_end, note "
                   "FROM test_event_log WHERE device_id = %s "
                   "ORDER BY ts_start DESC LIMIT 200", (device_id,))
    if log.empty:
        st.info("No injections or handling events logged yet "
                "(python -m aqua.testlog start ...).")
    else:
        log["ts_start"] = log["ts_start"].map(lc.fmt_local)
        log["ts_end"] = log["ts_end"].map(lc.fmt_local)
        st.dataframe(log, hide_index=True, width="stretch")
        st.caption("Bench events from aqua.testlog and labelled events from "
                   "sim/simulate.py (note says which).")
else:
    st.info("test_event_log table not found.")
