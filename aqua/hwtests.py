"""Hardware test table H1-H8 with measured values beside targets (prompt 4E).

    python -m aqua.hwtests --soak-start "2026-12-07 18:00" \
        --soak-end "2026-12-10 18:00" --samples real_samples.csv \
        --h5-ph-shift-v 0.0012 --h6-notes "12:40-12:52 router restart" \
        --out docs/member4/hardware_test_results.md

Sources (nothing is typed in by hand except where stated):
  H1 pH      check buffer from the latest pH calibration + real samples CSV
  H2 EC      check points from the latest EC calibration + real samples CSV
  H3 turb.   levels from the latest turbidity calibration
  H4 temp.   points from the latest temperature calibration
  H5         drift per day from sensor_reading over the soak window
             (15-min medians, least-squares slope); pH shift with the EC
             board on/off from --h5-ph-shift-v (volts, measured with
             bring-up step 5), converted with the calibrated pH slope
  H6         completeness per 24 h block of the soak window; gap causes
             from --h6-notes
  H7         median(ts_server - ts_device) over the soak window, plus the
             live page's 15 s refresh as the worst case
  H8         not run: DO probe cut from the sprint scope

A test is PASS or FAIL only when its evidence is complete; otherwise it is
recorded as not decided, with the reason. Calibrations are the ones in use
(device_calibration holds accepted calibrations only). Simulator rows
(fw_version "sim-...") are never used. Results go to hardware_test, Member
4's proposed table (docs/member4/hardware_test_table.sql), when it exists
and --dry-run is not given; --out writes them as Markdown either way.

Real samples CSV columns:
  device_id, sensor (ph|ec), sample, sensor_value, reference_value,
  reference_instrument, taken_at, operator, witness, notes
"""

from __future__ import annotations

import argparse
import csv
import math
import os
import statistics
import sys
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from aqua import sensor_math as sm
from aqua.config import SIM_FW_PREFIX
from aqua.hw_targets import DESCRIPTION, TARGET

# Bench sheet sensor name -> device_calibration.parameter (aqua/config.py).
CAL_PARAMETER = {"temperature": "temp", "ph": "ph", "ec": "ec",
                 "turbidity": "turbidity"}

PH_MAE_MAX = 0.2
EC_REL_MAX = 0.10
TURB_CV_MAX = 0.05
TEMP_MAX = 0.5
PH_DRIFT_PER_DAY = 0.1
EC_DRIFT_PCT_PER_DAY = 5.0
PH_SHIFT_MAX = 0.05
COMPLETE_MIN = 0.95
SOAK_DAYS = 3
LATENCY_MAX_S = 30.0
PAGE_REFRESH_S = 15.0     # live page refresh (dashboard/live_common.py)


@dataclass
class TestResult:
    code: str
    measured: str
    passed: bool | None
    n: int | None = None
    metrics: dict = field(default_factory=dict)
    notes: str = ""


def _metrics(errors):
    e = list(errors)
    if not e:
        return {"n": 0}
    return {"n": len(e), "bias": statistics.fmean(e),
            "mae": statistics.fmean(abs(x) for x in e),
            "rmse": math.sqrt(statistics.fmean(x * x for x in e)),
            "max_abs_error": max(abs(x) for x in e)}


# ---------------------------------------------------------------------------
# Inputs
# ---------------------------------------------------------------------------
SAMPLE_COLS = ["device_id", "sensor", "sample", "sensor_value",
               "reference_value", "reference_instrument", "taken_at",
               "operator", "witness", "notes"]


def read_samples(path: str | None, device_id: str) -> list[dict]:
    if not path:
        return []
    out, errors = [], []
    with open(path, newline="", encoding="utf-8-sig") as f:
        reader = csv.DictReader(f)
        missing = [c for c in SAMPLE_COLS if c not in (reader.fieldnames or [])]
        if missing:
            raise SystemExit(f"samples CSV missing columns: {', '.join(missing)}")
        for i, r in enumerate(reader, start=2):
            r = {k: (v or "").strip() for k, v in r.items() if k}
            if not any(r.values()):
                continue
            blank = [c for c in SAMPLE_COLS if c != "notes" and not r[c]]
            if blank:
                errors.append(f"line {i}: blank {', '.join(blank)}")
                continue
            if r["sensor"] not in ("ph", "ec"):
                errors.append(f"line {i}: sensor must be ph or ec")
                continue
            if r["device_id"] != device_id:
                continue
            try:
                r["sensor_value"] = float(r["sensor_value"])
                r["reference_value"] = float(r["reference_value"])
            except ValueError:
                errors.append(f"line {i}: sensor_value and reference_value "
                              "must be numbers")
                continue
            out.append(r)
    if errors:
        raise SystemExit("samples CSV has problems:\n  " + "\n  ".join(errors))
    return out


def latest_calibration(conn, device_id: str, sensor: str) -> dict | None:
    """The calibration in use for `sensor` (bench sheet name)."""
    row = conn.execute(
        "SELECT cal_id, performed_at, points_json, coeffs_json "
        "FROM device_calibration WHERE device_id = %s AND parameter = %s "
        "ORDER BY performed_at DESC, cal_id DESC LIMIT 1",
        (device_id, CAL_PARAMETER[sensor])).fetchone()
    if not row:
        return None
    coeffs = row[3] or {}
    return {"cal_id": row[0], "calibrated_at": row[1], "raw_points": row[2] or [],
            "coefficients": coeffs, "metrics": coeffs.get("checks") or {}}


def _check_rows(cal: dict) -> list[dict]:
    return [r for r in (cal.get("raw_points") or []) if r.get("role") == "check"]


# ---------------------------------------------------------------------------
# H1-H4 from calibrations
# ---------------------------------------------------------------------------
def h1(cal: dict | None, samples: list[dict]) -> TestResult:
    errs, notes = [], []
    n_buffer = 0
    if cal and cal["coefficients"].get("ph_m") is not None:
        m, c = cal["coefficients"]["ph_m"], cal["coefficients"]["ph_c"]
        for r in _check_rows(cal):
            errs.append(sm.ph_from_voltage(float(r["raw_value"]), m, c)
                        - float(r["reference_value"]))
            n_buffer += 1
    else:
        notes.append("no pH calibration with coefficients")
    ph_samples = [s for s in samples if s["sensor"] == "ph"]
    errs += [s["sensor_value"] - s["reference_value"] for s in ph_samples]
    met = _metrics(errs)
    if not errs:
        return TestResult("H1", "-", None, 0, met, "; ".join(notes + ["no data"]))
    measured = (f"MAE {met['mae']:.3f} pH, bias {met['bias']:+.3f}, max "
                f"{met['max_abs_error']:.3f} ({n_buffer} buffer + "
                f"{len(ph_samples)} real samples)")
    passed: bool | None = met["mae"] <= PH_MAE_MAX
    if n_buffer < 1 or len(ph_samples) < 3:
        notes.append("not decided: needs 1 independent buffer and 3 real "
                     "samples vs a lab meter")
        passed = None
    return TestResult("H1", measured, passed, met["n"], met, "; ".join(notes))


def h2(cal: dict | None, samples: list[dict]) -> TestResult:
    rel, notes, n_std = [], [], 0
    if cal and cal["coefficients"].get("ec_g") is not None:
        g = cal["coefficients"]["ec_g"]
        for r in _check_rows(cal):
            pred = sm.ec25(float(r["raw_value"]), float(r["sample_temp_c"]), g)
            ref = float(r["reference_value"])
            rel.append(100.0 * (pred - ref) / ref)
            n_std += 1
    else:
        notes.append("no EC calibration with coefficients")
    ec_samples = [s for s in samples if s["sensor"] == "ec"]
    rel += [100.0 * (s["sensor_value"] - s["reference_value"]) / s["reference_value"]
            for s in ec_samples]
    met = _metrics(rel)
    if not rel:
        return TestResult("H2", "-", None, 0, met, "; ".join(notes + ["no data"]))
    measured = (f"worst {met['max_abs_error']:.1f}% of reading, bias "
                f"{met['bias']:+.1f}%, MAE {met['mae']:.1f}% ({n_std} standards/"
                f"dilutions/tap + {len(ec_samples)} real samples)")
    passed: bool | None = met["max_abs_error"] <= EC_REL_MAX * 100
    if n_std < 4 or len(ec_samples) < 1:
        notes.append("not decided: needs 84 standard, two dilutions, tap water "
                     "and at least one real sample")
        passed = None
    return TestResult("H2", measured, passed, met["n"], met, "; ".join(notes))


def h3(cal: dict | None) -> TestResult:
    if not cal:
        return TestResult("H3", "-", None, 0, {}, "no turbidity calibration")
    levels = (cal["metrics"] or {}).get("levels") or []
    if not levels:
        return TestResult("H3", "-", None, 0, {}, "calibration has no levels")
    cvs = [lv["cv"] for lv in levels if lv.get("cv") is not None]
    mono = bool((cal["metrics"] or {}).get("monotonic"))
    worst = max(cvs) if cvs else None
    reps = min(lv["n"] for lv in levels)
    worst_txt = "n/a" if worst is None else f"{worst:.1%}"
    measured = (f"monotonic: {'yes' if mono else 'NO'}; worst CV {worst_txt}; "
                f"{len(levels)} levels, >= {reps} repeats each")
    mode = (cal["coefficients"] or {}).get("mode")
    if mode == "ntu_line":
        measured += "; NTU line fitted (in-sample)"
    else:
        measured += "; relative index (no NTU)"
    passed: bool | None = mono and worst is not None and worst <= TURB_CV_MAX \
        and len(cvs) == len(levels)
    notes = ""
    if reps < 10:
        passed, notes = None, "not decided: H3 needs 10 repeats per level"
    return TestResult("H3", measured, passed, sum(lv["n"] for lv in levels),
                      {"levels": levels}, notes)


def h4(cal: dict | None) -> TestResult:
    if not cal:
        return TestResult("H4", "-", None, 0, {}, "no temperature calibration")
    met = cal["metrics"] or {}
    steps = {r.get("step") for r in (cal["raw_points"] or [])
             if r.get("role") == "point"}
    if not met.get("n"):
        return TestResult("H4", "-", None, 0, met, "calibration has no points")
    off = (cal["coefficients"] or {}).get("t_off", 0.0)
    measured = (f"max error {met['max_abs_error']:.2f} C, bias "
                f"{met['bias']:+.2f} C after offset {off:+.2f} C")
    passed: bool | None = met["max_abs_error"] <= TEMP_MAX
    notes = "offset fitted and checked on the same points"
    if len(steps) < 3:
        passed, notes = None, "not decided: needs ice, about 25 C and about 40 C"
    return TestResult("H4", measured, passed, met["n"], met, notes)


# ---------------------------------------------------------------------------
# H5-H7 from soak data
# ---------------------------------------------------------------------------
def _soak_readings(conn, device_id, start, end):
    """Node readings in the window: (ts, received, ph, ec, fault, range).

    fault = any FAULT_* quality flag, range = any RANGE_* flag. Simulator rows
    are left out here; test-event windows are left out in h5.
    """
    return conn.execute(
        "SELECT r.ts_device, r.ts_server, r.ph, r.ec_us_cm_25c, "
        "EXISTS (SELECT 1 FROM unnest(r.quality_flags) f WHERE f LIKE 'FAULT%%'), "
        "EXISTS (SELECT 1 FROM unnest(r.quality_flags) f WHERE f LIKE 'RANGE%%') "
        "FROM sensor_reading r WHERE r.device_id = %s AND r.ts_device >= %s "
        "AND r.ts_device < %s AND coalesce(r.fw_version, '') NOT LIKE %s "
        "ORDER BY r.ts_device",
        (device_id, start, end, SIM_FW_PREFIX + "%")).fetchall()


def _test_windows(conn, device_id, start, end):
    return conn.execute(
        "SELECT ts_start, ts_end FROM test_event_log WHERE device_id = %s "
        "AND ts_start < %s AND ts_end >= %s", (device_id, end, start)).fetchall()


def _slope_per_day(points):
    """Least-squares slope (units per day) of (datetime, value) points."""
    if len(points) < 3:
        return None
    t0 = points[0][0]
    xs = [(t - t0).total_seconds() / 86400.0 for t, _ in points]
    ys = [v for _, v in points]
    xbar, ybar = statistics.fmean(xs), statistics.fmean(ys)
    sxx = sum((x - xbar) ** 2 for x in xs)
    if sxx == 0:
        return None
    return sum((x - xbar) * (y - ybar) for x, y in zip(xs, ys)) / sxx


def _medians_15min(rows, idx):
    buckets: dict[datetime, list[float]] = {}
    for r in rows:
        if r[idx] is None:
            continue
        key = r[0].replace(minute=r[0].minute // 15 * 15, second=0, microsecond=0)
        buckets.setdefault(key, []).append(float(r[idx]))
    return [(k, statistics.median(v)) for k, v in sorted(buckets.items())]


def h5(rows, windows, ph_shift_v, ph_cal, span: timedelta) -> TestResult:
    def in_test(ts):
        return any(a <= ts <= b for a, b in windows)

    clean = [r for r in rows if not r[4] and not r[5] and not in_test(r[0])]
    notes = ["15-min medians; readings flagged or inside logged test events "
             "left out; tap water itself may vary, so drift is an upper bound"]
    ph_pts, ec_pts = _medians_15min(clean, 2), _medians_15min(clean, 3)
    ph_slope, ec_slope = _slope_per_day(ph_pts), _slope_per_day(ec_pts)
    ec_mean = statistics.fmean(v for _, v in ec_pts) if ec_pts else None
    ec_pct = (100.0 * ec_slope / ec_mean) if ec_slope is not None and ec_mean else None
    shift = None
    if ph_shift_v is not None:
        m = (ph_cal or {}).get("coefficients", {}).get("ph_m") if ph_cal else None
        if m is None:
            notes.append("pH shift given in volts but no pH slope to convert it")
        else:
            shift = abs(m * ph_shift_v)
    parts = []
    parts.append("pH drift " + ("n/a" if ph_slope is None else f"{ph_slope:+.3f}/day"))
    parts.append("EC drift " + ("n/a" if ec_pct is None else f"{ec_pct:+.2f}%/day"))
    parts.append("pH shift from EC board " + ("not measured" if shift is None
                                              else f"{shift:.3f} pH"))
    met = {"ph_slope_per_day": ph_slope, "ec_slope_pct_per_day": ec_pct,
           "ph_shift": shift, "points_15min": len(ph_pts),
           "hours": span.total_seconds() / 3600}
    passed: bool | None = None
    if None not in (ph_slope, ec_pct, shift):
        passed = (abs(ph_slope) <= PH_DRIFT_PER_DAY
                  and abs(ec_pct) <= EC_DRIFT_PCT_PER_DAY
                  and shift <= PH_SHIFT_MAX)
    else:
        notes.append("not decided: needs pH and EC soak data and the EC on/off "
                     "pH shift")
    if span < timedelta(hours=72):
        notes.append(f"soak window is {span.total_seconds() / 3600:.0f} h, "
                     "shorter than the 72 h in the report: not decided")
        passed = None
    return TestResult("H5", "; ".join(parts), passed, len(clean), met,
                      "; ".join(notes))


def h6(rows, start, end, gap_notes, tz) -> TestResult:
    minutes = {r[0].replace(second=0, microsecond=0) for r in rows}
    blocks = []
    t = start
    while t + timedelta(days=1) <= end:
        b_end = t + timedelta(days=1)
        count = sum(1 for m in minutes if t <= m < b_end)
        blocks.append({"from": t.astimezone(tz).strftime("%d %b %H:%M"),
                       "readings": count, "percent": 100.0 * count / 1440})
        t = b_end
    gaps = []
    ordered = sorted(minutes)
    for a, b in zip([start] + ordered, ordered + [end]):
        if b - a > timedelta(minutes=5):
            gaps.append(f"{a.astimezone(tz):%d %b %H:%M}-{b.astimezone(tz):%H:%M} "
                        f"({(b - a).total_seconds() / 60:.0f} min)")
    if not blocks:
        return TestResult("H6", "-", None, len(minutes), {},
                          "soak window shorter than one day")
    worst = min(b["percent"] for b in blocks)
    measured = (f"worst day {worst:.1f}% of 1,440 ({len(blocks)} full days); "
                f"{len(gaps)} gap(s) > 5 min")
    passed: bool | None = worst >= COMPLETE_MIN * 100
    notes = []
    if gaps:
        notes.append("gaps: " + "; ".join(gaps))
        if not gap_notes:
            passed = None
            notes.append("not decided: give the cause of every gap with --h6-notes")
        else:
            notes.append("causes: " + gap_notes)
    if len(blocks) < SOAK_DAYS:
        passed = None
        notes.append(f"not decided: needs {SOAK_DAYS} full days, have {len(blocks)}")
    return TestResult("H6", measured, passed, len(minutes),
                      {"days": blocks, "gaps": gaps}, "; ".join(notes))


def h7(rows) -> TestResult:
    lat = [(r[1] - r[0]).total_seconds() for r in rows if r[1] is not None]
    if not lat:
        return TestResult("H7", "-", None, 0, {}, "no readings in the window")
    med = statistics.median(lat)
    p90 = sorted(lat)[max(0, math.ceil(0.9 * len(lat)) - 1)]
    worst_page = med + PAGE_REFRESH_S
    measured = (f"median {med:.1f} s to database (90th pct {p90:.1f} s); "
                f"+ up to {PAGE_REFRESH_S:.0f} s page refresh = {worst_page:.1f} s")
    notes = ("ts is when sampling starts, so latency includes the ~5 s of "
             "sampling; page refresh counted at its worst case")
    return TestResult("H7", measured, worst_page <= LATENCY_MAX_S, len(lat),
                      {"median_s": med, "p90_s": p90,
                       "median_plus_refresh_s": worst_page}, notes)


# ---------------------------------------------------------------------------
# Output
# ---------------------------------------------------------------------------
def markdown(results: list[TestResult], device_id: str, window: str) -> str:
    lines = [f"# Hardware test results, {device_id}", "",
             f"Soak window: {window}. Generated by `python -m aqua.hwtests` "
             "from the database; every measured value traces to "
             "device_calibration, sensor_reading or the samples CSV.", "",
             "| ID | Target | Measured | n | Result | Notes |",
             "|---|---|---|---|---|---|"]
    word = {True: "PASS", False: "FAIL", None: "Not decided"}
    for r in results:
        res = "Not run" if r.code == "H8" else word[r.passed]
        lines.append(f"| {r.code} | {TARGET[r.code]} | {r.measured} | "
                     f"{'' if r.n is None else r.n} | {res} | "
                     f"{r.notes.replace('|', '/')} |")
    lines += ["", "Shortened tests (agreed in the sprint plan): H6 over 3 "
              "days instead of 7; H8 not run because the DO probe is cut.", ""]
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="python -m aqua.hwtests",
                                description="Build the H1-H8 result table.")
    p.add_argument("--device", default="node-01")
    p.add_argument("--soak-start", required=True, help="e.g. 2026-12-07 18:00")
    p.add_argument("--soak-end", required=True)
    p.add_argument("--samples", help="real samples vs lab meter CSV")
    p.add_argument("--h5-ph-shift-v", type=float,
                   help="pH voltage change with EC board on vs off (bring-up step 5)")
    p.add_argument("--h6-notes", help="cause of every gap, in words")
    p.add_argument("--tz", default="Asia/Kolkata")
    p.add_argument("--out", help="also write the table as Markdown here")
    p.add_argument("--dry-run", action="store_true", help="do not save")
    args = p.parse_args(argv)

    import psycopg
    from psycopg.types.json import Jsonb

    tz = ZoneInfo(args.tz)

    def parse(s):
        t = datetime.fromisoformat(s)
        return t if t.tzinfo else t.replace(tzinfo=tz)

    start, end = parse(args.soak_start), parse(args.soak_end)
    if end <= start:
        raise SystemExit("--soak-end must be after --soak-start")
    from dotenv import load_dotenv

    load_dotenv(Path(__file__).resolve().parents[1] / ".env")
    url = os.environ.get("DATABASE_URL")
    if not url:
        raise SystemExit("DATABASE_URL is not set (see .env.example)")
    samples = read_samples(args.samples, args.device)
    with psycopg.connect(url) as conn:
        cals = {s: latest_calibration(conn, args.device, s)
                for s in ("ph", "ec", "turbidity", "temperature")}
        rows = _soak_readings(conn, args.device, start, end)
        windows = _test_windows(conn, args.device, start, end)
        results = [
            h1(cals["ph"], samples), h2(cals["ec"], samples), h3(cals["turbidity"]),
            h4(cals["temperature"]),
            h5(rows, windows, args.h5_ph_shift_v, cals["ph"], end - start),
            h6(rows, start, end, args.h6_notes, tz), h7(rows),
            TestResult("H8", "-", None, None, {}, "DO probe cut from sprint scope"),
        ]
        has_table = conn.execute(
            "SELECT to_regclass('hardware_test') IS NOT NULL").fetchone()[0]
        if not args.dry_run and not has_table:
            print("NOTE: table hardware_test does not exist (Member 4's proposal, "
                  "docs/member4/hardware_test_table.sql): results not saved to "
                  "the database. Use --out to keep them.", file=sys.stderr)
        if not args.dry_run and has_table:
            for r in results:
                conn.execute(
                    "INSERT INTO hardware_test (device_id, test_code, description, "
                    "target, measured, n, passed, metrics, notes) VALUES "
                    "(%s,%s,%s,%s,%s,%s,%s,%s,%s)",
                    (args.device, r.code, DESCRIPTION[r.code], TARGET[r.code],
                     r.measured, r.n, r.passed, Jsonb(_clean(r.metrics)), r.notes))
            conn.commit()
    window = f"{start.astimezone(tz):%d %b %Y %H:%M} to {end.astimezone(tz):%d %b %Y %H:%M} ({args.tz})"
    md = markdown(results, args.device, window)
    print(md)
    if args.out:
        with open(args.out, "w", encoding="utf-8") as f:
            f.write(md)
    if args.dry_run:
        print("DRY RUN: nothing saved to hardware_test.")
    return 0


def _clean(o):
    if isinstance(o, float) and (math.isnan(o) or math.isinf(o)):
        return None
    if isinstance(o, dict):
        return {k: _clean(v) for k, v in o.items()}
    if isinstance(o, list):
        return [_clean(v) for v in o]
    if isinstance(o, datetime):
        return o.isoformat()
    return o


if __name__ == "__main__":
    sys.exit(main())
