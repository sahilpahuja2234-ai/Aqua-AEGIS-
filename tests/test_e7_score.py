"""E7 scorer tests. Every time and count is a made-up fixture, not a bench result.

Run:  python -m pytest tests/test_e7_score.py -v      (database tests skip without DATABASE_URL)
"""
import json
from datetime import datetime, timedelta, timezone

import pytest
from psycopg.types.json import Jsonb

from ml import e7_score as e7
from workers import monitor

T0 = datetime(2026, 12, 1, 0, 0, tzinfo=timezone.utc)


def at(minute):
    return T0 + timedelta(minutes=minute)


def alarm(minute, method="z_score", parameter="ec_us_cm_25c", until=None, suppressed=False):
    return e7.Alarm(method, parameter, at(minute), at(until or minute), suppressed)


BASE = (at(0), at(1440))
TIMES = [at(i) for i in range(1440)]
METHODS = ["rule_only", "z_score"]


def run(events, alarms, **kw):
    return e7.score(events, alarms, BASE, TIMES, METHODS, **kw)


def test_window_edges_and_latency():
    events = [e7.Event(1, "salt", at(2000), at(2015))]
    for minute, found in ((1999, False), (2000, True), (2015, True), (2016, False)):
        assert run(events, [alarm(minute)])["z_score"]["detected"] == found, minute
    r = run(events, [alarm(2003), alarm(2009)])["z_score"]
    assert (r["median_latency_s"], r["p90_latency_s"]) == (180, 180)


def test_grace_counts_later_alarms_but_never_reaches_the_next_event():
    events = [e7.Event(1, "salt", at(2000), at(2015)), e7.Event(2, "acid", at(2018), at(2030))]
    r = run(events, [alarm(2019, parameter="ph")], grace=timedelta(minutes=10))["z_score"]
    assert [r["per_event"][i]["detected"] for i in (1, 2)] == [False, True]


def test_rule_and_z_score_are_separate_and_ensemble_is_their_union():
    events = [e7.Event(1, "salt", at(2000), at(2015)), e7.Event(2, "mud", at(2200), at(2215))]
    r = run(events, [alarm(2002), alarm(2205, "rule_only", "turbidity_ntu")])
    assert (r["z_score"]["detected"], r["rule_only"]["detected"], r["ensemble"]["detected"]) \
        == (1, 1, 2)
    assert r["ensemble"]["detected_on_expected_parameter"] == 2


def test_median_and_nearest_rank_p90():
    events = [e7.Event(i, "salt", at(2000 + 200 * i), at(2015 + 200 * i)) for i in range(10)]
    r = run(events, [alarm(2000 + 200 * i + i + 1) for i in range(10)])["z_score"]
    assert (r["median_latency_s"], r["p90_latency_s"]) == (5.5 * 60, 9 * 60)


def test_suppressed_alarm_is_not_a_detection_and_passes_handling():
    events = [e7.Event(1, "salt", at(2000), at(2015)), e7.Event(2, "handling", at(2200), at(2202))]
    r = run(events, [alarm(2003, suppressed=True), alarm(2201, suppressed=True)])["z_score"]
    assert (r["detected"], r["handling_passed"], r["handling_suppressed_alarms"]) == (0, 1, 1)
    r = run(events, [alarm(2201)])["z_score"]
    assert (r["injections"], r["handling_passed"]) == (1, 0)


def test_false_alarms_are_merged_episodes_per_day_of_data():
    events = [e7.Event(1, "salt", at(2000), at(2015))]
    noisy = [alarm(100), alarm(108, parameter="ph"), alarm(300), alarm(400, suppressed=True)]
    assert run(events, noisy)["z_score"]["false_alarms"] == 2
    half = e7.score(events, noisy, BASE, TIMES[::2], METHODS)["z_score"]
    assert half["false_alarms_per_day"] == pytest.approx(4.0)     # 2 in half a day of data


def test_alarm_already_running_is_reported_not_counted():
    events = [e7.Event(1, "salt", at(2000), at(2015))]
    r = run(events, [alarm(1998, until=2010)])["z_score"]
    assert (r["detected"], r["already_alarming"]) == (0, 1)


def test_isolation_forest_fitting_period_is_not_counted_as_clean():
    events = [e7.Event(1, "salt", at(2000), at(2015))]
    methods = ["z_score", "isolation_forest"]
    r = e7.score(events, [], BASE, TIMES, methods, if_fit_end=at(1440))
    assert r["isolation_forest"]["false_alarms_per_day"] is None
    r = e7.score(events, [], BASE, TIMES, methods, if_fit_end=at(720))
    assert r["isolation_forest"]["baseline_readings"] == 720


def test_baseline_with_an_event_in_it_is_refused():
    with pytest.raises(ValueError, match="clean baseline"):
        run([e7.Event(1, "salt", at(100), at(115))], [])


# ---------- with a database: monitor.py writes the events, e7 reads them ----------

def test_end_to_end_with_the_real_monitor(db, tmp_path, capsys):
    start = datetime.now(timezone.utc).replace(second=0, microsecond=0) - timedelta(minutes=300)
    for i in range(300):
        ec = 420 + (i * 7) % 11 - 5 + (250 if 240 <= i < 255 else 0)
        db.execute(
            "INSERT INTO sensor_reading (device_id, ts_device, temp_c, ph, ec_us_cm_25c, "
            "turbidity_ntu, fw_version) VALUES ('node-01', %s, %s, %s, %s, %s, '0.2.0')",
            (start + timedelta(minutes=i), 26 + 0.05 * ((i * 7) % 11), 7.4 + 0.01 * ((i * 3) % 11),
             ec, 3 + 0.1 * ((i * 5) % 11)))
    db.execute("INSERT INTO test_event_log (device_id, ts_start, ts_end, kind, note) "
               "VALUES ('node-01', %s, %s, 'salt', 'bench: fixture')",
               (start + timedelta(minutes=240), start + timedelta(minutes=255)))
    import os
    assert monitor.run_once(os.environ["DATABASE_URL"], lookback_min=10_000)
    argv = ["--baseline-start", (start + timedelta(minutes=60)).isoformat(),
            "--baseline-hours", "2", "--out", str(tmp_path), "--log-db"]
    assert e7.main(argv) == 0, capsys.readouterr().err
    z = json.loads((tmp_path / "e7_summary.json").read_text())["methods"]["z_score"]
    assert (z["detected"], z["injections"], z["median_latency_s"]) == (1, 1, 120)
    assert db.execute("SELECT count(*) FROM model_run WHERE experiment = 'E7'").fetchone()[0] == 1
    assert "not run" in capsys.readouterr().out                   # Isolation Forest is off


def test_real_scoring_ignores_simulated_rows(db):
    db.execute("INSERT INTO test_event_log (device_id, ts_start, ts_end, kind, note) "
               "VALUES ('node-01', %s, %s, 'salt', 'simulated: x')", (at(0), at(5)))
    db.execute("INSERT INTO sensor_event (device_id, ts_start, ts_end, kind, method, details) "
               "VALUES ('node-01', %s, %s, 'spike', 'mad_zscore', %s)",
               (at(1), at(1), Jsonb({"synthetic": True})))
    from psycopg.rows import dict_row
    db.row_factory = dict_row
    assert e7.load(db, "node-01", synthetic=False) == ([], [], [])
    events, alarms, _ = e7.load(db, "node-01", synthetic=True)
    assert (len(events), len(alarms)) == (1, 1)