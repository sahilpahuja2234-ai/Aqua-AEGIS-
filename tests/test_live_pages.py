"""Tests for the live pages (prompt 4D).

Rules checked: the TV goes grey after 5 minutes without data and on a fault
flag; it always shows the screening line; it never says "safe" and never
shows an ML class; turbidity is a change indicator, not NTU. All readings
here are SYNTHETIC test data written into the throwaway test database.
"""

import re
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pandas as pd
import psycopg
import pytest
from streamlit.testing.v1 import AppTest

from dashboard import live_common as lc
from m4_db import m4_db  # noqa: F401  (fixture)

PAGES = Path(__file__).resolve().parents[1] / "dashboard" / "pages"
NOW = datetime.now(timezone.utc).replace(microsecond=0)


def insert_readings(url, minutes, end=None, fault_last=False, ph=7.2,
                    v_turb=2.9, last_v_turb=None, fw="0.4.0"):
    """Rows as ingest/app.py stores them: turbidity_ntu is always NULL, so
    every reading carries NO_CAL_TURB; FAULT_* flags mark a sensor fault."""
    end = end or NOW
    with psycopg.connect(url) as conn:
        for i in range(minutes):
            ts = end - timedelta(minutes=minutes - 1 - i)
            last = i == minutes - 1
            flags = ["NO_CAL_TURB"] + (["FAULT_PH"] if fault_last and last else [])
            conn.execute(
                "INSERT INTO sensor_reading (device_id, ts_device, ts_server, "
                "temp_c, ph, ec_us_cm_25c, v_ph, v_tds, v_turb, rssi, uptime_s, "
                "fw_version, quality_flags) VALUES ('node-01', %s, %s, 26.0, %s, "
                "450, 1.42, 0.61, %s, -60, %s, %s, %s)",
                (ts, ts + timedelta(seconds=4), ph,
                 last_v_turb if (last and last_v_turb) else v_turb, i * 60,
                 fw, flags))
        conn.commit()


def add_turbidity_calibration(url, v_clear=3.0):
    with psycopg.connect(url) as conn:
        conn.execute(
            "INSERT INTO device_calibration (device_id, parameter, points_json, "
            "coeffs_json, performed_at, valid_until) VALUES ('node-01', "
            "'turbidity', '[]', %s, now(), now() + interval '7 days')",
            (psycopg.types.json.Jsonb({"v_clear": v_clear}),))
        conn.commit()


def add_prediction(url, pred_class="Acceptable", proba=0.7, ood=False, shap=None):
    """live_prediction is stored on the newest reading (workers/inference.py)."""
    with psycopg.connect(url) as conn:
        run = conn.execute(
            "INSERT INTO model_run (experiment, feature_set, split_scheme, "
            "metrics_json) VALUES ('E2-live', 'test', 'test', '{}') "
            "RETURNING run_id").fetchone()[0]
        rid = conn.execute("SELECT reading_id FROM sensor_reading "
                           "ORDER BY ts_device DESC LIMIT 1").fetchone()[0]
        conn.execute(
            "INSERT INTO live_prediction (reading_id, run_id, pred_class, "
            "pred_proba, ood_flag, shap_json) VALUES (%s, %s, %s, %s, %s, %s)",
            (rid, run, pred_class, proba, ood,
             None if shap is None else psycopg.types.json.Jsonb(shap)))
        conn.commit()


def page_text(at) -> str:
    parts = [m.value for m in at.markdown] + [c.value for c in at.caption]
    parts += [str(m.value) for m in at.metric] + [i.value for i in at.info]
    return "\n".join(parts)


def run_page(name, **query):
    at = AppTest.from_file(str(PAGES / name), default_timeout=60)
    for k, v in query.items():
        at.query_params[k] = v
    at.run()
    assert not at.exception, [e.value for e in at.exception]
    return at


# ---------------------------------------------------------------- unit level
def test_ph_limit_status_and_no_safe_wording():
    recent = pd.DataFrame({"ts": [NOW], "v_turb": [4.2], "fault_flag": [False]})
    latest = {"ts": NOW, "temp_c": 25.0, "ph": 9.1, "ec_us_cm_25c": 400.0,
              "fault_flag": False, "fw": "0.4.0"}
    tiles, grey = lc.build_tiles(latest, recent, NOW, None)
    ph = next(t for t in tiles if t.key == "ph")
    assert grey is None and ph.kind == "outside" and "Outside" in ph.status
    latest["ph"] = 7.0
    tiles, _ = lc.build_tiles(latest, recent, NOW, None)
    assert next(t for t in tiles if t.key == "ph").kind == "within"
    text = " ".join(f"{t.title} {t.status} {t.label}" for t in tiles)
    assert not re.search(r"\bsafe\b", text, re.I)


def test_stale_after_five_minutes_and_fault_flag():
    recent = pd.DataFrame(columns=["ts", "v_turb", "fault_flag"])
    fresh = {"ts": NOW - timedelta(minutes=4, seconds=50), "ph": 7.0,
             "fault_flag": False}
    assert lc.build_tiles(fresh, recent, NOW, None)[1] is None
    old = dict(fresh, ts=NOW - timedelta(minutes=5, seconds=10))
    tiles, grey = lc.build_tiles(old, recent, NOW, None)
    assert grey.startswith("No current data") and all(t.kind == "grey" for t in tiles)
    faulty = dict(fresh, fault_flag=True)
    assert "fault" in lc.build_tiles(faulty, recent, NOW, None)[1]
    assert lc.build_tiles(None, recent, NOW, None)[1] == "No reading received yet"


def test_turbidity_change_direction():
    ts = [NOW - timedelta(minutes=m) for m in range(600, -1, -1)]
    v = [4.0] * len(ts)
    df = pd.DataFrame({"ts": ts, "v_turb": v, "fault_flag": [False] * len(ts)})
    steady = lc.turbidity_change(df, NOW, 4.4)
    assert steady["direction"] == "Steady"
    assert steady["index"] == pytest.approx(100 * 0.4 / 4.4)
    df.loc[df.index[-10:], "v_turb"] = 3.0  # output falls: cloudier
    rising = lc.turbidity_change(df, NOW, None)
    assert rising["direction"].startswith("Rising") and rising["index"] is None
    assert rising["change_pct"] == pytest.approx(25.0)


def test_completeness_and_gaps():
    end = datetime(2026, 12, 8, 6, 30, tzinfo=timezone.utc)  # 12:00 IST
    start = end - timedelta(hours=2)
    ts = [start + timedelta(minutes=i) for i in range(120) if not 30 <= i < 45]
    df = pd.DataFrame({"ts": ts})
    comp = lc.completeness(df, start, end)
    assert int(comp["readings"].sum()) == 105
    assert float(comp["percent"].iloc[0]) == pytest.approx(87.5)
    gp = lc.gaps(df, end)
    assert len(gp) == 1 and gp.iloc[0]["minutes"] == 16.0


# ---------------------------------------------------------------- pages
def test_tv_view_fresh_data(m4_db):
    insert_readings(m4_db, 120)
    add_turbidity_calibration(m4_db)
    add_prediction(m4_db, "PoorOrWorse", 0.9)   # a model class must never reach the TV
    at = run_page("9_TV_View.py", device="node-01")
    text = page_text(at)
    assert "Screening only, not a drinking-water safety certificate" in text
    assert 'class="tv-grey"' not in text
    assert "Within IS 10500 range" in text
    assert "Relative index, not NTU" in text and "Steady" in text
    assert "PoorOrWorse" not in text and "Acceptable" not in text
    assert not re.search(r"\bsafe\b", text, re.I)
    assert "NTU" not in text.replace("not NTU", "")


def test_tv_view_goes_grey_when_stale(m4_db):
    insert_readings(m4_db, 30, end=NOW - timedelta(minutes=7))
    text = page_text(run_page("9_TV_View.py"))
    assert 'class="tv-grey"' in text and "No current data" in text
    assert 'class="tile grey"' in text
    assert "within" not in re.findall(r'class="tile (\w+)"', text)
    assert "Screening only" in text


def test_tv_view_goes_grey_on_fault_flag(m4_db):
    insert_readings(m4_db, 30, fault_last=True)
    text = page_text(run_page("9_TV_View.py"))
    assert "Sensor fault flag" in text
    assert set(re.findall(r'class="tile (\w+)"', text)) == {"grey"}


def test_tv_view_empty_database(m4_db):
    text = page_text(run_page("9_TV_View.py"))
    assert "No reading received yet" in text and "Screening only" in text


def test_live_monitoring_page(m4_db):
    insert_readings(m4_db, 180, last_v_turb=2.2)
    add_turbidity_calibration(m4_db)
    add_prediction(m4_db, shap={"ph": 0.1, "ec_us_cm": -0.2, "temp_c": 0.05})
    with psycopg.connect(m4_db) as conn:   # as workers/monitor.py writes events
        conn.execute("INSERT INTO sensor_event (device_id, ts_start, ts_end, kind, "
                     "parameter, score, method, details) VALUES ('node-01', "
                     "now() - interval '30 min', now() - interval '20 min', "
                     "'spike', 'ec_us_cm_25c', 5.2, 'mad_zscore', "
                     "'{\"suppressed\": true}')")
        conn.commit()
    at = run_page("7_Live_Monitoring.py")
    text = page_text(at)
    assert "Online" in text
    assert "Screening flag: Acceptable" in text and "Predicted" in text
    assert "Association" in text
    assert "1 event(s)" in text
    assert "Synthetic data" not in text and "Measured (sensor)" in text
    ev = next(df.value for df in at.dataframe if "kind" in df.value)
    assert ev.iloc[0]["alert"] == "muted (maintenance)"
    assert ev.iloc[0]["method"] == "mad_zscore"
    assert not re.search(r"\bsafe\b", text, re.I)


def test_live_monitoring_out_of_range_prediction_is_greyed(m4_db):
    insert_readings(m4_db, 10)
    add_prediction(m4_db, pred_class=None, proba=None, ood=True)
    text = page_text(run_page("7_Live_Monitoring.py"))
    assert "outside the model" in text and "Screening flag:" not in text


def test_simulator_rows_are_never_shown_as_measured(m4_db):
    insert_readings(m4_db, 30, fw="sim-0.1")
    text = page_text(run_page("7_Live_Monitoring.py"))
    assert "Synthetic data" in text and "Measured (sensor)" not in text
    tv = page_text(run_page("9_TV_View.py"))
    assert "simulator data" in tv and 'class="tv-grey"' in tv


def test_live_monitoring_offline(m4_db):
    insert_readings(m4_db, 10, end=NOW - timedelta(hours=2))
    text = page_text(run_page("7_Live_Monitoring.py"))
    assert "OFFLINE" in text and "No current data" in text


def test_sensor_node_page_and_maintenance_switch(m4_db):
    insert_readings(m4_db, 60)
    at = run_page("8_Sensor_Node.py")
    h = next(df.value for df in at.dataframe if "ID" in df.value)
    assert h[h["ID"] == "H1"].iloc[0]["Result"] == "Pending"
    assert h[h["ID"] == "H8"].iloc[0]["Result"] == "Not run"
    # the switch uses the device_maintenance interface from db/schema.sql
    at.toggle(key="maint").set_value(True).run()
    assert not at.exception
    with psycopg.connect(m4_db) as conn:
        assert conn.execute("SELECT count(*) FROM device_maintenance "
                            "WHERE ts_end IS NULL").fetchone()[0] == 1
    assert lc.maintenance_on("node-01")
    tv = page_text(run_page("9_TV_View.py"))
    assert "Maintenance in progress" in tv
    at.toggle(key="maint").set_value(False).run()
    with psycopg.connect(m4_db) as conn:
        assert conn.execute("SELECT count(*) FROM device_maintenance "
                            "WHERE ts_end IS NOT NULL").fetchone()[0] == 1
    assert not lc.maintenance_on("node-01")


def test_schema_check_passes_on_team_schema(m4_db):
    assert lc.check_schema() == []
