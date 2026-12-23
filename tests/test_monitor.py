"""Tests for the monitor worker. Every number is a made-up fixture, NOT a bench or real limit.

Run:  DATABASE_URL=postgresql://... python -m pytest tests/test_monitor.py -v
(the pure-function tests run without a database)
"""
import os
import random
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from aqua import config
from workers import anomaly, monitor

T0 = datetime(2026, 12, 1, 6, 0, tzinfo=timezone.utc)
ROOT = Path(__file__).parents[1]


def at(minute):
    return T0 + timedelta(minutes=minute)


def wiggle(i, base, step):
    """Small deterministic noise, never the same twice in a row."""
    return base + step * ((i * 7) % 11 - 5)


def series(n, **overrides):
    """n one-minute readings. override: column=function(minute) -> value or None to keep."""
    out = []
    for i in range(n):
        r = {"reading_id": i, "ts_device": at(i), "quality_flags": [],
             "temp_c": wiggle(i, 26.0, 0.05), "ph": wiggle(i, 7.4, 0.01),
             "ec_us_cm_25c": wiggle(i, 420.0, 1.0), "turbidity_ntu": wiggle(i, 3.0, 0.1)}
        for column, f in overrides.items():
            value = f(i)
            if value is not None:
                r[column] = value
        out.append(r)
    return out


# ---------- pure rules ----------

def test_robust_z_matches_the_report_formula():
    base = [1, 2, 3, 4, 5]                           # median 3, MAD 1
    z, how = anomaly.robust_z(10, base)
    assert (z, how) == (pytest.approx(0.6745 * 7), "mad")


def test_mad_zero_falls_back_to_mean_absolute_deviation():
    base = [5.0] * 8 + [6.0] * 2                     # median 5, MAD 0, mean abs dev 0.2
    z, how = anomaly.robust_z(7.0, base)
    assert (z, how) == (pytest.approx(2 / (1.253314 * 0.2)), "mean_abs_dev")


def test_flat_baseline_is_not_scored_without_a_floor():
    assert anomaly.robust_z(9.0, [5.0] * 40) == (None, "flat_baseline")
    assert anomaly.robust_z(9.0, [5.0] * 40, floor=0.5) == (pytest.approx(8.0), "floor")


def test_floor_stops_a_quiet_baseline_from_exaggerating():
    base = [26.0] * 39 + [26.0625]
    assert anomaly.robust_z(26.0625, base)[0] > 4
    assert anomaly.robust_z(26.0625, base, floor=0.1)[0] < 4


@pytest.mark.parametrize("high_minutes, flagged", [(2, False), (3, True)])
def test_zscore_needs_three_consecutive(high_minutes, flagged):
    rows = series(80, ec_us_cm_25c=lambda i: 700.0 if 70 <= i < 70 + high_minutes else None)
    hits = anomaly.zscore_flags(rows, "ec_us_cm_25c")
    assert [(i, j) for i, j, _, _ in hits] == ([(70, 72)] if flagged else [])


def test_zscore_ignores_faulty_readings_and_needs_a_baseline():
    rows = series(80, ec_us_cm_25c=lambda i: 700.0 if i >= 70 else None)
    for r in rows[70:]:
        r["quality_flags"] = ["FAULT_EC"]
    assert anomaly.zscore_flags(rows, "ec_us_cm_25c") == []
    short = series(20, ec_us_cm_25c=lambda i: 700.0 if i >= 17 else None)
    assert anomaly.zscore_flags(short, "ec_us_cm_25c") == []


def test_stuck_needs_30_identical_and_a_gap_breaks_the_run():
    assert anomaly.stuck_runs(series(29, ph=lambda i: 7.0), "ph") == []
    assert len(anomaly.stuck_runs(series(30, ph=lambda i: 7.0), "ph")[0]) == 30
    rows = series(40, ph=lambda i: 7.0)
    for r in rows[20:]:
        r["ts_device"] += timedelta(minutes=10)
    assert anomaly.stuck_runs(rows, "ph") == []


def test_rate_jumps_use_the_limit_and_skip_gaps():
    rows = series(5, ph=lambda i: 9.0 if i >= 3 else 7.0)
    assert [i for i, _ in anomaly.rate_jumps(rows, "ph", 1.0)] == [3]
    assert anomaly.rate_jumps(rows, "ph", None) == []
    for r in rows[3:]:
        r["ts_device"] += timedelta(minutes=10)
    assert anomaly.rate_jumps(rows, "ph", 1.0) == []


@pytest.mark.parametrize("column, value, expected", [
    ("ph", 7.0, ("within", "Measured (sensor)")), ("ph", 9.0, ("outside", "Measured (sensor)")),
    ("turbidity_ntu", 3.0, ("above_acceptable", "Measured (sensor)")),
    ("ec_us_cm_25c", 1200.0, ("above_acceptable", "Derived")),
    ("temp_c", 30.0, ("no_limit", None)), ("ph", None, ("no_value", None))])
def test_limit_status(column, value, expected):
    assert anomaly.limit_status(column, value) == expected


# ---------- with the database ----------

@pytest.fixture
def mdb(db):                                          # `db` comes from conftest.py
    db.execute((ROOT / "db" / "add_device_maintenance.sql").read_text(encoding="utf-8"))
    return db


def insert(con, rows, arrived=None):
    for r in rows:
        con.execute(
            "INSERT INTO sensor_reading (device_id, ts_device, ts_server, temp_c, ph, "
            "ec_us_cm_25c, turbidity_ntu, quality_flags) VALUES ('node-01',%s,%s,%s,%s,%s,%s,%s)",
            (r["ts_device"], arrived or r["ts_device"], r["temp_c"], r["ph"],
             r["ec_us_cm_25c"], r["turbidity_ntu"], r["quality_flags"]))


def run(minute, **kw):
    assert monitor.run_once(os.environ["DATABASE_URL"], now=at(minute), **kw)


def events(con, where="true"):
    return con.execute("SELECT kind, parameter, method, ts_start, ts_end, details FROM "
                       f"sensor_event WHERE {where} ORDER BY ts_start, kind").fetchall()


def salt(i):
    return 700.0 + (i % 3) if 100 <= i < 106 else None


def test_clean_data_raises_nothing(mdb):
    insert(mdb, series(120))
    run(119, lookback_min=200)
    assert events(mdb) == []


from datetime import datetime, timezone

def test_salt_pulse_gives_one_event_however_often_the_worker_runs(mdb):
    rows = series(110, ec_us_cm_25c=salt)
    for upto in range(95, 111):  # the worker running once a minute
        insert(mdb, rows[upto - 1:upto] if upto > 95 else rows[:95])
        run(upto - 1)

    got = events(mdb)

    assert [(e[0], e[1], e[2]) for e in got] == [
        ("spike", "ec_us_cm_25c", "mad_zscore")
    ]
    assert got[0][3:5] == (at(100), at(105))
    assert got[0][5]["suppressed"] is False

    actual = datetime.fromisoformat(
        got[0][5]["detected_reading_ts"]
    ).astimezone(timezone.utc)

    expected = at(102).astimezone(timezone.utc)

    assert actual == expected


@pytest.mark.parametrize("second_start, count", [(110, 1), (125, 2)])
def test_flags_within_10_minutes_merge(mdb, second_start, count):
    high = set(range(100, 103)) | set(range(second_start, second_start + 3))
    insert(mdb, series(135, ec_us_cm_25c=lambda i: 700.0 if i in high else None))
    run(134, lookback_min=200)
    assert len(events(mdb)) == count


def test_maintenance_records_the_event_but_suppresses_it(mdb):
    mdb.execute("INSERT INTO device_maintenance (device_id, ts_start, ts_end) "
                "VALUES ('node-01', %s, %s)", (at(98), at(110)))
    insert(mdb, series(115, ec_us_cm_25c=salt))
    run(114, lookback_min=200)
    assert [e[5]["suppressed"] for e in events(mdb)] == [True]


def test_works_without_the_maintenance_table(db):
    insert(db, series(110, ec_us_cm_25c=salt))
    run(109, lookback_min=200)
    assert [e[5]["suppressed"] for e in events(db)] == [False]


def test_stuck_and_rate_flags_are_added_once(mdb, monkeypatch):
    monkeypatch.setitem(config.RATE_LIMITS, "turbidity_ntu", 20.0)      # fixture, not a bench value
    rows = series(40, ph=lambda i: 7.0, turbidity_ntu=lambda i: 60.0 if i >= 35 else None)
    insert(mdb, rows)
    run(39)
    run(39)
    flags = [f[0] for f in mdb.execute("SELECT quality_flags FROM sensor_reading "
                                       "ORDER BY ts_device").fetchall()]
    assert flags[0] == ["STUCK_PH"] and sorted(flags[35]) == ["RATE_TURB", "STUCK_PH"]
    assert [(e[0], e[1]) for e in events(mdb, "method = 'rule'")] == [
        ("flatline", "ph"), ("step", "turbidity_ntu")]


def test_range_flag_from_ingestion_becomes_an_event(mdb):
    rows = series(10)
    rows[5].update(ph=12.0, quality_flags=["RANGE_PH"])
    insert(mdb, rows)
    run(9)
    assert [(e[0], e[1], e[2]) for e in events(mdb)] == [("range", "ph", "rule")]


def test_only_the_newest_calibration_decides_expiry(mdb):
    def calibrate(parameter, done, until):
        mdb.execute("INSERT INTO device_calibration (device_id, parameter, points_json, "
                    "coeffs_json, performed_at, valid_until) VALUES "
                    "('node-01', %s, '[]', '{}', %s, %s)", (parameter, done, until))
    calibrate("ph", at(-100), at(-50))                # old and expired, but replaced:
    calibrate("ph", at(-10), at(5))                   # this one counts, expires at minute 5
    insert(mdb, series(10))
    run(9)
    flagged = mdb.execute("SELECT ts_device FROM sensor_reading WHERE 'CAL_EXPIRED' = "
                          "ANY(quality_flags) ORDER BY ts_device").fetchall()
    assert [f[0] for f in flagged] == [at(i) for i in range(6, 10)]


def test_offline_after_five_minutes_then_closed_when_data_returns(mdb):
    insert(mdb, series(10))
    run(14)                                           # exactly 5 minutes: still online
    assert events(mdb) == []
    run(15)
    run(16)
    assert [(e[0], e[3], e[4]) for e in events(mdb)] == [("offline", at(9), None)]
    insert(mdb, series(31)[30:])
    run(30)
    assert [(e[0], e[3], e[4]) for e in events(mdb)] == [("offline", at(9), at(30))]


def test_late_buffered_readings_are_still_checked(mdb):
    insert(mdb, series(110, ec_us_cm_25c=salt), arrived=at(600))      # flushed hours later
    run(600)
    assert [(e[0], e[3]) for e in events(mdb)] == [("spike", at(100))]


def test_isolation_forest_switch(mdb, monkeypatch, capsys):
    pytest.importorskip("sklearn")
    monkeypatch.setattr(config, "ISOFOREST_ENABLED", True)
    insert(mdb, series(10))
    run(30)                                           # unconfigured: warns, other checks still run
    assert "ISOFOREST_CONTAMINATION" in capsys.readouterr().out
    assert [e[0] for e in events(mdb)] == ["offline"]
    mdb.execute("DELETE FROM sensor_reading")
    mdb.execute("DELETE FROM sensor_event")
    monkeypatch.setattr(config, "ISOFOREST_BASELINE_START", T0)
    monkeypatch.setattr(config, "ISOFOREST_CONTAMINATION", 0.05)      # fixture only
    monkeypatch.setattr(config, "ISOFOREST_BASELINE_HOURS", 4)
    noise = random.Random(0)                          # random noise, all four channels jump
    rows = series(300)
    for i, r in enumerate(rows):
        jump = 1 if 270 <= i < 280 else 0
        r.update(temp_c=noise.gauss(26, 0.1) + 6 * jump, ph=noise.gauss(7.4, 0.02) - 1.4 * jump,
                 ec_us_cm_25c=noise.gauss(420, 3) + 480 * jump,
                 turbidity_ntu=noise.gauss(3, 0.3) + 57 * jump)
    insert(mdb, rows)
    run(299, lookback_min=100)
    found = events(mdb, "method = 'isolation_forest'")
    assert any(e[3] <= at(275) <= e[4] for e in found)
