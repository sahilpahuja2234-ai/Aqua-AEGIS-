"""Tests for aqua/hwtests.py and aqua/testlog.py (prompt 4E).

All readings and calibrations here are SYNTHETIC test data.
"""

import csv
from datetime import datetime, timedelta, timezone
from pathlib import Path

import psycopg

from aqua import calibration as cal
from aqua import hwtests, testlog
from m4_db import m4_db  # noqa: F401  (fixture)
import test_calibration as tc

START = datetime(2026, 12, 7, 12, 30, tzinfo=timezone.utc)   # 18:00 IST
END = START + timedelta(hours=72)


def soak(url, ph_per_day=0.02, ec_pct_per_day=1.0, skip=(), latency_s=4,
         fw="0.4.0"):
    with psycopg.connect(url) as conn:
        rows = []
        for i in range(72 * 60):
            ts = START + timedelta(minutes=i)
            if any(a <= i < b for a, b in skip):
                continue
            d = i / 1440
            rows.append((ts, ts + timedelta(seconds=latency_s), 7.3 + ph_per_day * d,
                         400 * (1 + ec_pct_per_day / 100 * d)))
        with conn.cursor() as cur:
            cur.executemany(
                "INSERT INTO sensor_reading (device_id, ts_device, ts_server, ph, "
                "ec_us_cm_25c, fw_version) VALUES ('node-01', %s, %s, %s, %s, %s)",
                [r + (fw,) for r in rows])
        conn.commit()


def samples_csv(tmp_path, ph_err=0.1, ec_rel=0.05, n_ph=3):
    p = tmp_path / "samples.csv"
    with open(p, "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=hwtests.SAMPLE_COLS)
        w.writeheader()
        for i in range(n_ph):
            w.writerow({"device_id": "node-01", "sensor": "ph", "sample": f"s{i}",
                        "sensor_value": 7.0 + ph_err, "reference_value": 7.0,
                        "reference_instrument": "lab meter", "taken_at": "2026-12-08",
                        "operator": "M4", "witness": "M3", "notes": ""})
        w.writerow({"device_id": "node-01", "sensor": "ec", "sample": "pond",
                    "sensor_value": 500 * (1 + ec_rel), "reference_value": 500,
                    "reference_instrument": "lab meter", "taken_at": "2026-12-08",
                    "operator": "M4", "witness": "M3", "notes": ""})
    return p


def calibrate_all(tmp_path):
    sheet = tc.write_sheet(tmp_path, tc.temp_rows() + tc.ph_rows(0.1)
                           + tc.ec_rows(0.05) + tc.turb_rows())
    assert cal.main(["run", str(sheet), "--log-dir", str(tmp_path / "log")]) == 0


def run(tmp_path, *extra):
    out = tmp_path / "results.md"
    rc = hwtests.main(["--soak-start", "2026-12-07 18:00",
                       "--soak-end", "2026-12-10 18:00", "--out", str(out), *extra])
    assert rc == 0
    return out.read_text()


def table(url):
    with psycopg.connect(url) as conn:
        rows = conn.execute("SELECT test_code, passed, measured, notes FROM "
                            "hardware_test ORDER BY test_code").fetchall()
    return {r[0]: r for r in rows}


def test_full_table_passes_with_complete_evidence(tmp_path, m4_db, capsys):
    calibrate_all(tmp_path)
    soak(m4_db, skip=[(600, 610)])          # one 10-minute gap
    md = run(tmp_path, "--samples", str(samples_csv(tmp_path)),
             "--h5-ph-shift-v", "0.004", "--h6-notes", "router restart")
    t = table(m4_db)
    assert set(t) == {f"H{i}" for i in range(1, 9)}
    for code in ("H1", "H2", "H3", "H4", "H5", "H6", "H7"):
        assert t[code][1] is True, (code, t[code])
    assert t["H8"][1] is None
    assert "MAE 0.100 pH" in t["H1"][2]
    assert "worst 5.0% of reading" in t["H2"][2]
    assert "pH drift +0.020/day" in t["H5"][2] and "EC drift +0.99%/day" in t["H5"][2]  # % of soak mean (406)
    assert "pH shift from EC board 0.022 pH" in t["H5"][2]   # 5.5 * 0.004
    assert "1 gap(s)" in t["H6"][2] and "router restart" in t["H6"][3]
    assert "median 4.0 s" in t["H7"][2]
    assert "| H1 | MAE <= 0.2 pH | MAE 0.100 pH" in md     # measured beside target
    assert "Not run" in md


def test_incomplete_evidence_is_not_decided(tmp_path, m4_db, capsys):
    calibrate_all(tmp_path)
    soak(m4_db, skip=[(600, 610)])
    run(tmp_path, "--samples", str(samples_csv(tmp_path, n_ph=2)))
    t = table(m4_db)
    assert t["H1"][1] is None and "3 real samples" in t["H1"][3]
    assert t["H5"][1] is None            # no EC on/off pH shift given
    assert t["H6"][1] is None and "cause" in t["H6"][3]


def test_failures_are_reported_as_fail(tmp_path, m4_db, capsys):
    calibrate_all(tmp_path)
    soak(m4_db, ph_per_day=0.3, skip=[(100, 300)], latency_s=40)
    run(tmp_path, "--samples", str(samples_csv(tmp_path, ph_err=0.5, ec_rel=0.2)),
        "--h5-ph-shift-v", "0.004", "--h6-notes", "power cut")
    t = table(m4_db)
    assert t["H1"][1] is False and t["H2"][1] is False
    assert t["H5"][1] is False and t["H6"][1] is False and t["H7"][1] is False


def test_dry_run_saves_nothing(tmp_path, m4_db, capsys):
    soak(m4_db)
    rc = hwtests.main(["--soak-start", "2026-12-07 18:00",
                       "--soak-end", "2026-12-10 18:00", "--dry-run"])
    assert rc == 0 and "DRY RUN" in capsys.readouterr().out
    assert table(m4_db) == {}


def test_simulator_rows_and_test_events_are_left_out(tmp_path, m4_db, capsys):
    soak(m4_db, fw="sim-0.1")                 # synthetic only: nothing to judge
    t = run(tmp_path, "--dry-run")
    assert "no readings in the window" in t
    assert "worst day 0.0% of 1,440" in t


def test_hardware_test_results_show_on_sensor_node_page(tmp_path, m4_db, capsys):
    from test_live_pages import run_page

    calibrate_all(tmp_path)
    soak(m4_db, skip=[(600, 610)])
    run(tmp_path, "--samples", str(samples_csv(tmp_path)))
    at = run_page("8_Sensor_Node.py")
    h = next(df.value for df in at.dataframe if "ID" in df.value)
    assert h[h["ID"] == "H1"].iloc[0]["Result"] == "PASS"
    assert h[h["ID"] == "H8"].iloc[0]["Result"] == "Not run"


def test_without_the_proposed_table_results_still_go_to_out(tmp_path, m4_db, capsys):
    with psycopg.connect(m4_db) as conn:
        conn.execute("DROP TABLE hardware_test")
        conn.commit()
    soak(m4_db)
    t = run(tmp_path)
    assert "| H7 |" in t
    assert "hardware_test does not exist" in capsys.readouterr().err


def test_testlog_start_end_list(tmp_path, m4_db, capsys):
    open_file = tmp_path / "open.json"

    def log(*argv):
        return testlog.main(list(argv), open_file=open_file)

    assert log("start", "salt", "--detail", "NaCl 2 g/L in 5 L",
               "--operator", "M4", "--at", "2026-12-11 10:00") == 0
    assert log("start", "acid", "--detail", "vinegar 10 mL",
               "--operator", "M4", "--at", "2026-12-11 10:05") == 1
    assert "still open" in capsys.readouterr().err
    log("list")
    assert "OPEN  salt" in capsys.readouterr().out
    assert log("end", "--at", "2026-12-11 10:20") == 0
    assert "20.0 min" in capsys.readouterr().out
    assert log("end") == 1                    # nothing open any more
    assert log("add", "warm_water", "--start", "2026-12-11 11:00", "--end",
               "2026-12-11 11:30", "--detail", "40 C water", "--operator", "M4") == 0
    capsys.readouterr()
    log("list")
    listing = capsys.readouterr().out
    assert "salt" in listing and "warm_water" in listing and "OPEN" not in listing
    with psycopg.connect(m4_db) as conn:
        r = conn.execute("SELECT ts_start, ts_end, note FROM test_event_log "
                         "WHERE kind = 'salt'").fetchone()
    assert r[0] == datetime(2026, 12, 11, 4, 30, tzinfo=timezone.utc)  # IST
    assert r[1] - r[0] == timedelta(minutes=20)
    assert r[2] == "bench: NaCl 2 g/L in 5 L (operator: M4)"


def test_testlog_rejects_end_before_start(tmp_path, m4_db, capsys):
    open_file = tmp_path / "open.json"
    testlog.main(["start", "mud", "--detail", "kaolin", "--operator", "M4",
                  "--at", "2026-12-11 10:00"], open_file=open_file)
    assert testlog.main(["end", "--at", "2026-12-11 09:00"], open_file=open_file) == 1
    assert open_file.exists()                 # still open, nothing written
    assert testlog.main(["add", "mud", "--start", "2026-12-11 10:00", "--end",
                         "2026-12-11 09:00", "--detail", "x", "--operator", "M4"],
                        open_file=open_file) == 1
    with psycopg.connect(m4_db) as conn:
        assert conn.execute("SELECT count(*) FROM test_event_log").fetchone()[0] == 0


def test_testlog_kinds_match_the_schema():
    schema = (Path(__file__).parents[1] / "db" / "schema.sql").read_text()
    line = next(x for x in schema.splitlines() if "kind" in x and "salt" in x)
    assert set(testlog.KINDS) == {k.strip() for k in line.split("--")[1].split("|")}
