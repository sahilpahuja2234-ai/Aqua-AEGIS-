"""Tests for aqua/calibration.py.

All numbers here are SYNTHETIC test inputs built from known coefficients, so
each test can check that the script recovers them and applies the report's
acceptance limits. None of them is a real bench reading.
"""

import csv
import io
import json
from datetime import timedelta

import psycopg
import pytest
from psycopg.rows import dict_row

from aqua import calibration as cal
from aqua import config
from aqua import sensor_math as sm
from m4_db import m4_db  # noqa: F401  (fixture)

M, C = -5.5, 15.0     # synthetic pH line
G = 1.2               # synthetic EC gain


def v_for_ph(ph):
    return (ph - C) / M


def row(sensor, role, step, raw, ref="", unit="", temp="", when="2026-12-07 10:00",
        raw_unit=None, witness="Member 3"):
    return {
        "device_id": "node-01", "sensor": sensor, "role": role, "step": step,
        "reference_value": ref, "reference_unit": unit,
        "reference_source": "test" if ref != "" else "",
        "raw_value": raw, "raw_unit": raw_unit or cal.RAW_UNIT[sensor],
        "sample_temp_c": temp, "taken_at": when, "operator": "Member 4",
        "witness": witness, "notes": "",
    }


def write_sheet(tmp_path, rows):
    p = tmp_path / "sheet.csv"
    with open(p, "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=cal.COLUMNS)
        w.writeheader()
        w.writerows(rows)
    return p


def ph_rows(check_error=0.1):
    return [
        row("ph", "fit", "buffer 6.86", f"{v_for_ph(6.86):.6f}", 6.86, "pH", 25),
        row("ph", "fit", "buffer 4.01", f"{v_for_ph(4.01):.6f}", 4.01, "pH", 25),
        row("ph", "check", "buffer 9.18",
            f"{v_for_ph(9.18 + check_error):.6f}", 9.18, "pH", 25),
    ]


def v_for_ec(ec, temp=25.0):
    # invert eq. (5) numerically for test data
    lo, hi = 0.0, 3.0
    for _ in range(80):
        mid = (lo + hi) / 2
        if sm.ec25(mid, temp, G) < ec:
            lo = mid
        else:
            hi = mid
    return lo


def ec_rows(check_rel_error=0.05):
    rows = [row("ec", "fit", "1413 standard", f"{v_for_ec(1413):.6f}", 1413,
                "uS/cm", 25)]
    for step, ref in [("84 standard", 84), ("1:1", 706), ("1:3", 353), ("tap", 350)]:
        rows.append(row("ec", "check", step,
                        f"{v_for_ec(ref * (1 + check_rel_error)):.6f}", ref,
                        "uS/cm", 25))
    return rows


def temp_rows(error=0.2):
    return [row("temperature", "point", s, ref + error, ref, "C")
            for s, ref in [("ice", 0.1), ("room", 25.0), ("warm", 40.0)]]


def turb_rows(levels=((4.40, 0.01), (3.60, 0.01), (2.80, 0.01))):
    rows = []
    for i, (v, spread) in enumerate(levels):
        for k in range(10):
            jitter = spread * (1 if k % 2 else -1)  # averages to zero
            rows.append(row("turbidity", "level", f"L{i}", f"{v + jitter:.4f}"))
    return rows


# ---------------------------------------------------------------- sheet rules
def test_template_has_blank_reading_cells():
    rows = list(csv.DictReader(io.StringIO(cal.template("node-01"))))
    assert rows and all(r["raw_value"] == "" for r in rows)
    assert all(r["reference_value"] == "" for r in rows)
    assert sum(r["sensor"] == "turbidity" for r in rows) == 40


def test_blank_reading_is_refused_never_filled(tmp_path):
    rows = ph_rows()
    rows[1]["raw_value"] = ""
    with pytest.raises(cal.SheetError, match="blank raw_value"):
        cal.read_sheet(write_sheet(tmp_path, rows))


def test_witness_is_required(tmp_path):
    rows = ph_rows()
    rows[0]["witness"] = ""
    with pytest.raises(cal.SheetError, match="witness"):
        cal.read_sheet(write_sheet(tmp_path, rows))


def test_non_number_and_bad_role_are_reported(tmp_path):
    rows = ph_rows()
    rows[0]["raw_value"] = "1,48"
    rows[2]["role"] = "level"
    with pytest.raises(cal.SheetError) as e:
        cal.read_sheet(write_sheet(tmp_path, rows))
    assert "not a number" in str(e.value) and "not valid for ph" in str(e.value)


def test_ph_and_ec_need_sample_temperature(tmp_path):
    rows = ph_rows()
    rows[0]["sample_temp_c"] = ""
    with pytest.raises(cal.SheetError, match="sample_temp_c"):
        cal.read_sheet(write_sheet(tmp_path, rows))


# ---------------------------------------------------------------- per sensor
def test_ph_recovers_line_and_accepts_small_error(tmp_path):
    res = cal.calibrate_ph(cal.read_sheet(write_sheet(tmp_path, ph_rows(0.1))), None)
    assert res.coefficients["ph_m"] == pytest.approx(M, rel=1e-4)
    assert res.coefficients["ph_c"] == pytest.approx(C, rel=1e-4)
    assert res.metrics["max_abs_error"] == pytest.approx(0.1, abs=1e-3)
    assert res.accepted is True
    cmd = res.serial_commands()[0].split()
    assert cmd[:3] == ["CAL", "SET", "ph_m"]
    assert float(cmd[3]) == pytest.approx(M, rel=1e-4)


def test_ph_rejects_check_error_above_0_2(tmp_path):
    res = cal.calibrate_ph(cal.read_sheet(write_sheet(tmp_path, ph_rows(0.3))), None)
    assert res.accepted is False
    assert res.serial_commands() == []


def test_ph_rejects_slope_change_over_15_percent(tmp_path):
    rows = cal.read_sheet(write_sheet(tmp_path, ph_rows(0.05)))
    assert cal.calibrate_ph(rows, first_slope=M * 1.10).accepted is True
    assert cal.calibrate_ph(rows, first_slope=M * 1.30).accepted is False


def test_ph_without_check_is_not_accepted(tmp_path):
    res = cal.calibrate_ph(cal.read_sheet(write_sheet(tmp_path, ph_rows()[:2])), None)
    assert res.accepted is False


def test_ec_recovers_gain_and_checks_10_percent(tmp_path):
    good = cal.calibrate_ec(cal.read_sheet(write_sheet(tmp_path, ec_rows(0.05))))
    assert good.coefficients["ec_g"] == pytest.approx(G, rel=1e-6)
    assert good.accepted is True
    assert good.metrics["max_abs_error"] == pytest.approx(5.0, abs=0.01)  # %
    bad = cal.calibrate_ec(cal.read_sheet(write_sheet(tmp_path, ec_rows(0.15))))
    assert bad.accepted is False
    assert any("piecewise" in m for m in bad.messages)


def test_temperature_offset_only_above_0_3(tmp_path):
    small = cal.calibrate_temperature(cal.read_sheet(write_sheet(tmp_path, temp_rows(0.2))))
    assert small.coefficients["t_off"] == 0.0 and small.accepted is True
    big = cal.calibrate_temperature(cal.read_sheet(write_sheet(tmp_path, temp_rows(0.4))))
    assert big.coefficients["t_off"] == pytest.approx(-0.4)
    assert big.metrics["max_abs_error"] == pytest.approx(0.0, abs=1e-9)
    assert big.accepted is True


def test_temperature_needs_three_conditions(tmp_path):
    res = cal.calibrate_temperature(
        cal.read_sheet(write_sheet(tmp_path, temp_rows()[:2])))
    assert res.accepted is False


def test_turbidity_relative_index_monotonic_and_cv(tmp_path):
    ok = cal.calibrate_turbidity(cal.read_sheet(write_sheet(tmp_path, turb_rows())))
    assert ok.accepted is True
    assert ok.coefficients == {"v_clear": pytest.approx(4.40), "mode": "relative_index"}
    lv = ok.metrics["levels"]
    assert lv[1]["turbidity_index"] == pytest.approx(100 * (4.40 - 3.60) / 4.40)
    not_mono = cal.calibrate_turbidity(cal.read_sheet(write_sheet(
        tmp_path, turb_rows(((4.4, 0.01), (4.5, 0.01))))))
    assert not_mono.accepted is False
    noisy = cal.calibrate_turbidity(cal.read_sheet(write_sheet(
        tmp_path, turb_rows(((4.4, 0.01), (3.0, 0.4))))))
    assert noisy.accepted is False


def test_turbidity_mixed_references_refused(tmp_path):
    rows = turb_rows()
    rows[0]["reference_value"], rows[0]["reference_unit"] = "0.5", "NTU"
    with pytest.raises(cal.SheetError, match="every level row or on none"):
        cal.read_sheet(write_sheet(tmp_path, rows))


def test_drift_reported_in_converted_units(tmp_path):
    rows = ph_rows(0.05) + [
        row("ph", "drift_pre", "buffer 6.86", f"{v_for_ph(6.86):.6f}", 6.86, "pH", 25,
            when="2026-12-07 18:00"),
        row("ph", "drift_post", "buffer 6.86", f"{v_for_ph(6.96):.6f}", 6.86, "pH", 25,
            when="2026-12-10 18:00"),
    ]
    sheet = cal.read_sheet(write_sheet(tmp_path, rows))
    fit = cal.calibrate_ph([r for r in sheet if not r.role.startswith("drift")], None)
    d = cal.drift_check("ph", sheet, fit.coefficients)
    step = d.metrics["steps"][0]
    assert step["change"] == pytest.approx(0.10, abs=1e-4)
    assert step["days_between"] == pytest.approx(3.0)
    assert d.accepted is None


# ---------------------------------------------------------------- end to end
def full_sheet(tmp_path):
    return write_sheet(tmp_path, temp_rows() + ph_rows() + ec_rows() + turb_rows())


def test_dry_run_prints_commands_and_saves_nothing(tmp_path, capsys):
    rc = cal.main(["run", str(full_sheet(tmp_path)), "--dry-run",
                   "--plots", str(tmp_path / "plots")])
    out = capsys.readouterr().out
    assert rc == 0
    assert "CAL SET ph_m" in out and "CAL SET ec_g" in out
    assert "CAL SET v_clear" in out and "CAL DATE 2026-12-07" in out
    assert "DRY RUN" in out
    assert len(list((tmp_path / "plots").glob("*.png"))) == 4


def run_saved(tmp_path, sheet):
    return cal.main(["run", str(sheet), "--log-dir", str(tmp_path / "log")])


def test_run_saves_to_device_calibration(tmp_path, m4_db, capsys):
    assert run_saved(tmp_path, full_sheet(tmp_path)) == 0
    with psycopg.connect(m4_db) as conn:
        rows = conn.execute(
            "SELECT parameter, coeffs_json, jsonb_array_length(points_json),"
            " valid_until - performed_at, performed_by, validation_mae, "
            "points_json->0 FROM device_calibration ORDER BY parameter").fetchall()
    got = {r[0]: r for r in rows}
    # the names workers/monitor.py looks up (aqua/config.py CALIBRATION_NAMES)
    assert set(got) == set(config.CALIBRATION_NAMES.values())
    assert got["ph"][1]["ph_m"] == pytest.approx(M, rel=1e-4)
    assert got["ph"][1]["checks"]["n"] == 1            # metrics kept for H1-H4
    assert got["ph"][2] == 3                           # raw points kept
    assert got["ph"][3].days == 14 and got["turbidity"][3].days == 7
    assert got["ec"][3] is None                        # no period in the report
    assert got["ph"][4] == "Member 4 (witness: Member 3)"
    assert got["ph"][5] is not None and got["turbidity"][5] is None
    first = got["ph"][6]                               # schema's point keys
    assert {"ref", "volts", "temp_c", "witness"} <= set(first)
    assert "reading_c" in got["temp"][6]
    logs = list((tmp_path / "log").glob("*.json"))
    assert len(logs) == 4


def test_rejected_calibration_is_logged_not_saved(tmp_path, m4_db, capsys):
    assert run_saved(tmp_path, write_sheet(tmp_path, ph_rows(0.5))) == 1
    out = capsys.readouterr().out
    assert "not saved to device_calibration (rejected)" in out
    with psycopg.connect(m4_db) as conn:
        assert conn.execute("SELECT count(*) FROM device_calibration").fetchone()[0] == 0
    [log] = (tmp_path / "log").glob("*.json")
    assert json.loads(log.read_text())["status"] == "rejected"


def test_saved_calibration_expires_for_the_monitor_worker(tmp_path, m4_db, capsys):
    """workers/monitor.py flags CAL_EXPIRED from our valid_until."""
    from workers import monitor

    assert run_saved(tmp_path, write_sheet(tmp_path, ph_rows())) == 0
    with psycopg.connect(m4_db, row_factory=dict_row) as conn:
        until = conn.execute("SELECT valid_until FROM device_calibration").fetchone()
        inside = {"reading_id": 1, "ts_device": until["valid_until"] - timedelta(days=1),
                  "temp_c": None, "ph": 7.0, "ec_us_cm_25c": None, "turbidity_ntu": None}
        after = dict(inside, reading_id=2,
                     ts_device=until["valid_until"] + timedelta(minutes=1))
        found = monitor.expired_calibrations(conn, "node-01", [inside, after])
    assert found == {2: {"CAL_EXPIRED"}}


def test_second_ph_calibration_uses_first_slope(tmp_path, m4_db, capsys):
    assert run_saved(tmp_path, write_sheet(tmp_path, ph_rows())) == 0
    # A probe whose slope fell by 30 % must be rejected on the next run.
    global M
    old = M
    try:
        M = old * 0.7
        rc = run_saved(tmp_path, write_sheet(tmp_path, ph_rows()))
    finally:
        M = old
    assert rc == 1
    assert "slope changed too much" in capsys.readouterr().out


def test_drift_only_sheet_uses_database_coefficients(tmp_path, m4_db, capsys):
    assert run_saved(tmp_path, write_sheet(tmp_path, ph_rows(0.05))) == 0
    drift = [
        row("ph", "drift_pre", "buffer 6.86", f"{v_for_ph(6.86):.6f}", 6.86, "pH",
            25, when="2026-12-07 18:00"),
        row("ph", "drift_post", "buffer 6.86", f"{v_for_ph(6.93):.6f}", 6.86, "pH",
            25, when="2026-12-10 18:00"),
    ]
    capsys.readouterr()
    assert run_saved(tmp_path, write_sheet(tmp_path, drift)) == 0
    out = capsys.readouterr().out
    assert "drift checks only" in out
    with psycopg.connect(m4_db) as conn:        # drift is never a calibration
        assert conn.execute("SELECT count(*) FROM device_calibration").fetchone()[0] == 1
    [log] = [f for f in (tmp_path / "log").glob("*.json") if "_drift" in f.name]
    d = json.loads(log.read_text())
    assert d["kind"] == "drift_check"
    assert d["metrics"]["steps"][0]["change"] == pytest.approx(0.07, abs=1e-3)
