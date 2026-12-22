"""Calibration from a bench sheet (prompt 4C; report sections V-G and V-H).

Usage
    python -m aqua.calibration template > bench_sheet.csv   # blank sheet
    python -m aqua.calibration run bench_sheet.csv --dry-run --plots plots/
    python -m aqua.calibration run bench_sheet.csv --plots plots/   # saves

What it does
    1. Reads the bench sheet CSV and refuses to run if any reading cell is
       blank or not a number. It never fills, guesses or defaults a reading.
    2. Computes coefficients per sensor:
         temperature  offset, applied only if |mean error| > 0.3 C   (V-H)
         pH           two-point line pH = m V + c from the fit buffers (V-H)
         EC           gain g in eq. (5) from the 1,413 uS/cm standard (V-G)
         turbidity    clear-water voltage for the relative index, eq. (7);
                      an NTU line only if every row has an NTU reference
    3. Applies the acceptance checks fixed in the report before testing:
         temperature  every point within 0.5 C after the offset       (H4)
         pH           check buffer error <= 0.2 pH; slope within 15 %
                      of the first accepted pH calibration             (V-H)
         EC           every check point within 10 % of reference       (H2)
         turbidity    monotonic with turbidity; CV <= 5 % per level    (H3)
    4. Reports n, bias, MAE, RMSE and maximum error for every comparison
       and draws an agreement plot (sensor minus reference against their
       mean). Every run (accepted, rejected, drift check) is written to the
       local log data/calibration_log/ (never committed). ACCEPTED
       calibrations only are saved to device_calibration (db/schema.sql):
         parameter       temp | ph | ec | turbidity (aqua/config.py names)
         points_json     every bench-sheet row, unchanged, plus ref, volts
                         (or reading_c for temperature) and temp_c
         coeffs_json     the coefficients, plus "method" and "checks" (the
                         error metrics) so H1-H4 can be rebuilt later
         validation_mae  MAE on the check points (pH, EC), all points
                         (temperature); none for turbidity
         valid_until     pH +14 days, turbidity +7 days, else none
       workers/monitor.py treats the newest row per parameter as the one in
       use, which is why a rejected run must never be stored there.
    5. Prints the serial commands that store accepted constants in the
       node's NVS (CAL SET ...). Rejected sensors get no commands.

Report Appendix C (the original calibration script) was not in the copy of
the report we worked from; this implements sections V-G and V-H directly.

Bench sheet columns
    device_id, sensor, role, step, reference_value, reference_unit,
    reference_source, raw_value, raw_unit, sample_temp_c, taken_at,
    operator, witness, notes

    sensor   temperature | ph | ec | turbidity
    role     point (temperature) | fit | check (ph, ec) | level (turbidity)
             | drift_pre | drift_post (any sensor; pair them by step)
    raw_value   DS18B20 C for temperature; volts for ph (v_ph), ec (v_tds)
                and turbidity (v_turb, at the ADC pin), as printed by the node's
                RAW serial command
    taken_at    e.g. 2026-12-07 10:15 (local time, see --tz)
    witness     required: Member 3 is present at every calibration
    notes       optional; everything else is required except that turbidity
                levels may leave reference_value and reference_unit blank
"""

from __future__ import annotations

import argparse
import csv
import io
import math
import os
import statistics
import sys
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path
from typing import Iterable
from zoneinfo import ZoneInfo

from aqua import sensor_math as sm

METHOD_VERSION = "aqua.calibration v1 (report V-G, V-H)"
ROOT = Path(__file__).resolve().parents[1]
LOG_DIR = ROOT / "data" / "calibration_log"
# Bench sheet sensor -> device_calibration.parameter (aqua/config.py).
CAL_PARAMETER = {"temperature": "temp", "ph": "ph", "ec": "ec",
                 "turbidity": "turbidity"}

COLUMNS = [
    "device_id", "sensor", "role", "step", "reference_value",
    "reference_unit", "reference_source", "raw_value", "raw_unit",
    "sample_temp_c", "taken_at", "operator", "witness", "notes",
]
SENSORS = ("temperature", "ph", "ec", "turbidity")
ROLES = {
    "temperature": {"point", "drift_pre", "drift_post"},
    "ph": {"fit", "check", "drift_pre", "drift_post"},
    "ec": {"fit", "check", "drift_pre", "drift_post"},
    "turbidity": {"level", "drift_pre", "drift_post"},
}
RAW_UNIT = {"temperature": "C", "ph": "V", "ec": "V", "turbidity": "V"}

# Acceptance rules, all from the report (sections V-H and Table X).
TEMP_OFFSET_ABOVE_C = 0.3      # apply an offset only above this mean error
TEMP_MAX_ERROR_C = 0.5         # H4
PH_MAX_CHECK_ERROR = 0.2       # V-H, H1
PH_MAX_SLOPE_CHANGE = 0.15     # V-H: "more than about 15 %"
EC_MAX_REL_ERROR = 0.10        # V-H, H2
TURB_MAX_CV = 0.05             # H3
TURB_TARGET_REPEATS = 10       # H3: 10 repeats per level
# Validity periods stated in the report: pH recalibrated every two weeks,
# clear-water turbidity voltage recorded weekly. No period is stated for
# temperature or EC, so those get none.
EXPIRY_DAYS = {"ph": 14, "turbidity": 7}


class SheetError(Exception):
    """The bench sheet cannot be used as it is."""


# ---------------------------------------------------------------------------
# Reading and validating the sheet
# ---------------------------------------------------------------------------
@dataclass
class Row:
    line: int
    raw: dict
    device_id: str
    sensor: str
    role: str
    step: str
    reference: float | None
    reference_unit: str
    value: float
    sample_temp_c: float | None
    taken_at: datetime


def _num(text: str, what: str, line: int, errors: list[str]) -> float | None:
    try:
        v = float(text)
    except ValueError:
        errors.append(f"line {line}: {what} '{text}' is not a number")
        return None
    if math.isnan(v) or math.isinf(v):
        errors.append(f"line {line}: {what} '{text}' is not a finite number")
        return None
    return v


def read_sheet(path: str | Path, tz: str = "Asia/Kolkata") -> list[Row]:
    zone = ZoneInfo(tz)
    with open(path, newline="", encoding="utf-8-sig") as f:
        reader = csv.DictReader(f)
        missing_cols = [c for c in COLUMNS if c not in (reader.fieldnames or [])]
        if missing_cols:
            raise SheetError(f"missing columns: {', '.join(missing_cols)}")
        rows, errors = [], []
        for i, rec in enumerate(reader, start=2):  # line 1 is the header
            rec = {k: (v or "").strip() for k, v in rec.items() if k}
            if not any(rec.values()):
                continue  # fully empty line
            sensor, role = rec["sensor"].lower(), rec["role"].lower()
            if sensor not in SENSORS:
                errors.append(f"line {i}: sensor '{rec['sensor']}' must be one "
                              f"of {', '.join(SENSORS)}")
                continue
            if role not in ROLES[sensor]:
                errors.append(f"line {i}: role '{rec['role']}' is not valid for "
                              f"{sensor} ({', '.join(sorted(ROLES[sensor]))})")
                continue
            required = ["device_id", "step", "raw_value", "raw_unit",
                        "taken_at", "operator", "witness"]
            # Turbidity has no reference standard unless a lab turbidimeter
            # was used, so its reference columns may stay blank.
            ref_optional = sensor == "turbidity"
            if not ref_optional:
                required += ["reference_value", "reference_unit",
                             "reference_source"]
            if sensor in ("ph", "ec"):
                required.append("sample_temp_c")
            blank = [c for c in required if not rec.get(c)]
            if blank:
                errors.append(f"line {i}: blank {', '.join(blank)} "
                              "(fill it from your measurement; nothing is "
                              "filled for you)")
                continue
            if rec["raw_unit"] != RAW_UNIT[sensor]:
                errors.append(f"line {i}: raw_unit for {sensor} must be "
                              f"'{RAW_UNIT[sensor]}', got '{rec['raw_unit']}'")
                continue
            value = _num(rec["raw_value"], "raw_value", i, errors)
            ref = None
            if rec.get("reference_value"):
                ref = _num(rec["reference_value"], "reference_value", i, errors)
                if ref is not None and not rec.get("reference_unit"):
                    errors.append(f"line {i}: reference_unit is blank")
            temp = None
            if rec.get("sample_temp_c"):
                temp = _num(rec["sample_temp_c"], "sample_temp_c", i, errors)
            try:
                when = datetime.fromisoformat(rec["taken_at"])
            except ValueError:
                errors.append(f"line {i}: taken_at '{rec['taken_at']}' is not a "
                              "date and time like 2026-12-07 10:15")
                continue
            if when.tzinfo is None:
                when = when.replace(tzinfo=zone)
            if value is None or (rec.get("reference_value") and ref is None):
                continue
            rows.append(Row(i, rec, rec["device_id"], sensor, role,
                            rec["step"], ref, rec.get("reference_unit", ""),
                            value, temp, when))
    if errors:
        raise SheetError("bench sheet has problems:\n  " + "\n  ".join(errors))
    if not rows:
        raise SheetError("bench sheet has no readings")
    if any(r.sensor == "turbidity" and r.role == "level" and r.reference
           is None for r in rows) and any(
               r.sensor == "turbidity" and r.role == "level"
               and r.reference is not None for r in rows):
        raise SheetError("turbidity levels: give an NTU reference on every "
                         "level row or on none")
    devices = {r.device_id for r in rows}
    if len(devices) != 1:
        raise SheetError(f"one device per sheet, found {sorted(devices)}")
    return rows


# ---------------------------------------------------------------------------
# Statistics
# ---------------------------------------------------------------------------
def error_metrics(errors: Iterable[float]) -> dict:
    e = list(errors)
    if not e:
        return {"n": 0}
    return {
        "n": len(e),
        "bias": statistics.fmean(e),
        "mae": statistics.fmean(abs(x) for x in e),
        "rmse": math.sqrt(statistics.fmean(x * x for x in e)),
        "max_abs_error": max(abs(x) for x in e),
    }


@dataclass
class Result:
    sensor: str
    accepted: bool | None
    coefficients: dict
    metrics: dict
    messages: list[str]
    rows: list[Row]
    method: str = METHOD_VERSION
    comparisons: list[dict] = field(default_factory=list)  # for the plot
    plot_kind: str = "absolute"   # absolute | relative | levels

    @property
    def calibrated_at(self) -> datetime:
        return max(r.taken_at for r in self.rows)

    @property
    def expires_at(self) -> datetime | None:
        days = EXPIRY_DAYS.get(self.sensor)
        if self.accepted and days:
            return self.calibrated_at + timedelta(days=days)
        return None

    def serial_commands(self) -> list[str]:
        if not self.accepted:
            return []
        keys = {"temperature": ["t_off"], "ph": ["ph_m", "ph_c"],
                "ec": ["ec_g"], "turbidity": ["v_clear"]}[self.sensor]
        return [f"CAL SET {k} {self.coefficients[k]:.6f}" for k in keys]


# ---------------------------------------------------------------------------
# Per-sensor calibration
# ---------------------------------------------------------------------------
def calibrate_temperature(rows: list[Row]) -> Result:
    pts = [r for r in rows if r.role == "point"]
    msgs: list[str] = []
    if not pts:
        return Result("temperature", False, {}, {"n": 0},
                      ["no temperature points"], rows)
    errors = [r.value - r.reference for r in pts]
    mean_err = statistics.fmean(errors)
    offset = -mean_err if abs(mean_err) > TEMP_OFFSET_ABOVE_C else 0.0
    if offset:
        msgs.append(f"mean error {mean_err:+.3f} C is above "
                    f"{TEMP_OFFSET_ABOVE_C} C: offset {offset:+.3f} C applied")
    else:
        msgs.append(f"mean error {mean_err:+.3f} C is within "
                    f"{TEMP_OFFSET_ABOVE_C} C: no offset applied")
    corrected = [e + offset for e in errors]
    metrics = error_metrics(corrected)
    metrics["mean_error_before_offset"] = mean_err
    accepted = metrics["max_abs_error"] <= TEMP_MAX_ERROR_C
    distinct = len({r.step for r in pts})
    if distinct < 3:
        accepted = False
        msgs.append("H4 needs three conditions (ice, about 25 C, about 40 C); "
                    f"sheet has {distinct}")
    msgs.append(f"max error after offset {metrics['max_abs_error']:.3f} C "
                f"(target <= {TEMP_MAX_ERROR_C} C)")
    msgs.append("note: the offset is fitted and checked on the same points")
    comps = [{"step": r.step, "reference": r.reference,
              "sensor": r.value + offset} for r in pts]
    return Result("temperature", accepted, {"t_off": offset}, metrics, msgs,
                  rows, comparisons=comps)


def calibrate_ph(rows: list[Row], first_slope: float | None) -> Result:
    fit = [r for r in rows if r.role == "fit"]
    check = [r for r in rows if r.role == "check"]
    msgs: list[str] = []
    refs = sorted({r.reference for r in fit})
    if len(refs) != 2:
        return Result("ph", False, {}, {"n": 0},
                      [f"pH needs fit rows at exactly two buffers (6.86 and "
                       f"4.01); found {len(refs)} distinct value(s)"], rows)
    # Repeats at the same buffer are averaged before the two-point fit.
    v = {ref: statistics.fmean(r.value for r in fit if r.reference == ref)
         for ref in refs}
    (p1, p2) = refs
    if v[p1] == v[p2]:
        return Result("ph", False, {}, {"n": 0},
                      ["both buffers gave the same voltage: probe or wiring "
                       "fault"], rows)
    m = (p1 - p2) / (v[p1] - v[p2])
    c = p1 - m * v[p1]
    coeffs = {"ph_m": m, "ph_c": c,
              "fit_points": [{"ph": ref, "v": v[ref]} for ref in refs]}
    temps = [r.sample_temp_c for r in fit]
    msgs.append(f"fit: pH = {m:.4f} V + {c:.4f} at {min(temps):.1f}-"
                f"{max(temps):.1f} C")
    accepted = True
    if not check:
        accepted = False
        msgs.append("no check buffer (9.18 or 10.01): cannot accept without "
                    "an independent check")
    errors = [sm.ph_from_voltage(r.value, m, c) - r.reference for r in check]
    metrics = error_metrics(errors)
    if check:
        ok = metrics["max_abs_error"] <= PH_MAX_CHECK_ERROR
        accepted = accepted and ok
        msgs.append(f"check: max error {metrics['max_abs_error']:.3f} pH "
                    f"(target <= {PH_MAX_CHECK_ERROR})")
    if first_slope is None:
        msgs.append("slope check: no earlier accepted pH calibration found; "
                    "this one becomes the reference slope")
    else:
        change = abs(m / first_slope - 1.0)
        metrics["slope_change_vs_first"] = change
        msgs.append(f"slope check: {change:.1%} change from the first "
                    f"calibration (limit {PH_MAX_SLOPE_CHANGE:.0%})")
        if change > PH_MAX_SLOPE_CHANGE:
            accepted = False
            msgs.append("slope changed too much: clean or replace the probe")
    comps = [{"step": r.step, "reference": r.reference,
              "sensor": sm.ph_from_voltage(r.value, m, c)} for r in check]
    return Result("ph", accepted, coeffs, metrics, msgs, rows,
                  comparisons=comps)


def calibrate_ec(rows: list[Row]) -> Result:
    fit = [r for r in rows if r.role == "fit"]
    check = [r for r in rows if r.role == "check"]
    msgs: list[str] = []
    if not fit:
        return Result("ec", False, {}, {"n": 0},
                      ["EC needs at least one fit row (1,413 uS/cm standard)"],
                      rows)
    polys = [sm.ec_poly(sm.v25(r.value, r.sample_temp_c)) for r in fit]
    if any(p <= 0 for p in polys):
        return Result("ec", False, {}, {"n": 0},
                      ["a fit row gives zero or negative EC: check wiring and "
                       "that the EC board was powered"], rows)
    # Least squares through the origin: g = sum(ref * P) / sum(P^2).
    g = sum(r.reference * p for r, p in zip(fit, polys)) / sum(p * p for p in polys)
    msgs.append(f"fit: g = {g:.5f} from {len(fit)} reading(s) of the standard")
    accepted = True
    if not check:
        accepted = False
        msgs.append("no check points (84 uS/cm, dilutions, tap water): "
                    "cannot accept without independent checks")
    rel, comps = [], []
    for r in check:
        pred = sm.ec25(r.value, r.sample_temp_c, g)
        rel.append((pred - r.reference) / r.reference)
        comps.append({"step": r.step, "reference": r.reference, "sensor": pred})
    metrics = error_metrics([x * 100.0 for x in rel])  # in percent
    metrics["units"] = "percent of reading"
    abs_metrics = error_metrics([c["sensor"] - c["reference"] for c in comps])
    metrics["absolute_us_cm"] = abs_metrics
    if check:
        worst = max(abs(x) for x in rel)
        ok = worst <= EC_MAX_REL_ERROR
        accepted = accepted and ok
        msgs.append(f"check: worst error {worst:.1%} of reading (target <= "
                    f"{EC_MAX_REL_ERROR:.0%} at every point)")
        if not ok and len(rel) >= 2:
            pairs = sorted(zip([c["reference"] for c in comps], rel))
            signs = {math.copysign(1, e) for _, e in pairs}
            if len(signs) == 1:
                msgs.append("all errors have the same sign: the report's fix is "
                            "a piecewise-linear correction fitted to the "
                            "standards and checked on a held-out point. "
                            "TODO: agree with Member 1 where it is applied "
                            "(server recompute from v_tds).")
    return Result("ec", accepted, {"ec_g": g}, metrics, msgs, rows,
                  comparisons=comps, plot_kind="relative")


def calibrate_turbidity(rows: list[Row]) -> Result:
    lv = [r for r in rows if r.role == "level"]
    msgs: list[str] = []
    order: list[str] = []
    for r in lv:
        if r.step not in order:
            order.append(r.step)
    if len(order) < 2:
        return Result("turbidity", False, {}, {"n": 0},
                      ["turbidity needs clear water plus at least one cloudier "
                       "level (first level listed = clear water)"], lv or rows)
    levels = []
    for name in order:
        vals = [r.value for r in lv if r.step == name]
        mean = statistics.fmean(vals)
        cv = (statistics.stdev(vals) / mean) if len(vals) >= 2 and mean else None
        levels.append({"level": name, "n": len(vals), "mean_v": mean, "cv": cv})
    v_clear = levels[0]["mean_v"]
    for lev in levels:
        lev["turbidity_index"] = sm.turbidity_index(lev["mean_v"], v_clear)
    monotonic = all(b["mean_v"] < a["mean_v"] for a, b in zip(levels, levels[1:]))
    cv_ok = all(lev["cv"] is not None and lev["cv"] <= TURB_MAX_CV
                for lev in levels)
    accepted = monotonic and cv_ok and v_clear > 0
    msgs.append(f"clear-water voltage v_clear = {v_clear:.4f} V "
                f"(level '{order[0]}')")
    msgs.append("monotonic: voltage falls at every cloudier level"
                if monotonic else
                "NOT monotonic: voltage does not fall at every cloudier level")
    for lev in levels:
        cv = "n/a (needs 2+ repeats)" if lev["cv"] is None else f"{lev['cv']:.2%}"
        msgs.append(f"  {lev['level']}: n={lev['n']} mean {lev['mean_v']:.4f} V "
                    f"TI {lev['turbidity_index']:.1f} % CV {cv}")
        if lev["n"] < TURB_TARGET_REPEATS:
            msgs.append(f"  {lev['level']}: H3 asks for {TURB_TARGET_REPEATS} "
                        "repeats per level")
    msgs.append(f"CV target <= {TURB_MAX_CV:.0%} at every level")
    coeffs: dict = {"v_clear": v_clear, "mode": "relative_index"}
    metrics: dict = {"n": len(lv), "levels": levels, "monotonic": monotonic}
    refs = [r for r in lv if r.reference is not None]
    if refs and len(refs) == len(lv) and all(r.reference_unit.upper() == "NTU"
                                             for r in refs):
        # NTU line only when every level was measured with a lab turbidimeter.
        xs, ys = [r.value for r in refs], [r.reference for r in refs]
        xbar, ybar = statistics.fmean(xs), statistics.fmean(ys)
        sxx = sum((x - xbar) ** 2 for x in xs)
        if sxx > 0:
            a = sum((x - xbar) * (y - ybar) for x, y in zip(xs, ys)) / sxx
            b = ybar - a * xbar
            coeffs.update({"mode": "ntu_line", "ntu_a": a, "ntu_b": b})
            metrics["ntu_fit"] = error_metrics(
                [(a * x + b) - y for x, y in zip(xs, ys)])
            msgs.append(f"NTU line: NTU = {a:.3f} V + {b:.3f} (fitted and "
                        "checked on the same standards; in-sample only)")
    else:
        msgs.append("no NTU standards on every row: relative index only "
                    "(report V-G); turbidity is never shown as NTU")
    return Result("turbidity", accepted, coeffs, metrics, msgs, rows,
                  plot_kind="levels")


def convert(sensor: str, value: float, coeffs: dict,
            temp_c: float | None) -> float:
    """Raw bench value to engineering units with given coefficients."""
    if sensor == "temperature":
        return value + coeffs.get("t_off", 0.0)
    if sensor == "ph":
        return sm.ph_from_voltage(value, coeffs["ph_m"], coeffs["ph_c"])
    if sensor == "ec":
        return sm.ec25(value, temp_c, coeffs["ec_g"])
    return sm.turbidity_index(value, coeffs["v_clear"])


def drift_check(sensor: str, rows: list[Row], coeffs: dict | None) -> Result | None:
    pre = {r.step: r for r in rows if r.role == "drift_pre"}
    post = {r.step: r for r in rows if r.role == "drift_post"}
    if not pre and not post:
        return None
    msgs, items = [], []
    unpaired = sorted(set(pre) ^ set(post))
    if unpaired:
        msgs.append(f"unpaired drift steps ignored: {', '.join(unpaired)}")
    for step in sorted(set(pre) & set(post)):
        a, b = pre[step], post[step]
        item = {"step": step, "reference": a.reference,
                "raw_pre": a.value, "raw_post": b.value,
                "raw_change": b.value - a.value}
        if coeffs:
            try:
                ca = convert(sensor, a.value, coeffs, a.sample_temp_c)
                cb = convert(sensor, b.value, coeffs, b.sample_temp_c)
                item.update({"pre": ca, "post": cb, "change": cb - ca})
                if sensor == "ec" and ca:
                    item["change_percent"] = 100.0 * (cb - ca) / ca
            except (KeyError, TypeError):
                pass
        items.append(item)
        days = (b.taken_at - a.taken_at).total_seconds() / 86400.0
        item["days_between"] = days
        msgs.append(f"  {step}: " + ", ".join(
            f"{k}={v:.4f}" for k, v in item.items()
            if isinstance(v, float)))
    if not coeffs:
        msgs.append("no coefficients available: drift reported in raw units")
    msgs.insert(0, "drift is reported, never corrected (report V-H)")
    return Result(sensor, None, coeffs or {}, {"n": len(items), "steps": items},
                  msgs, [r for r in rows if r.role.startswith("drift")],
                  method=METHOD_VERSION + " drift_check")


# ---------------------------------------------------------------------------
# Database
# ---------------------------------------------------------------------------
def _connect():
    import psycopg  # imported here so --dry-run works without a database
    from dotenv import load_dotenv

    load_dotenv(ROOT / ".env")
    url = os.environ.get("DATABASE_URL")
    if not url:
        raise SystemExit("DATABASE_URL is not set (see .env.example)")
    return psycopg.connect(url)


def first_accepted_ph_slope(conn, device_id: str) -> float | None:
    row = conn.execute(
        "SELECT coeffs_json->>'ph_m' FROM device_calibration "
        "WHERE device_id = %s AND parameter = 'ph' "
        "ORDER BY performed_at, cal_id LIMIT 1", (device_id,)).fetchone()
    return float(row[0]) if row and row[0] is not None else None


def latest_accepted_coeffs(conn, device_id: str, sensor: str) -> dict | None:
    row = conn.execute(
        "SELECT coeffs_json FROM device_calibration WHERE device_id = %s "
        "AND parameter = %s ORDER BY performed_at DESC, cal_id DESC LIMIT 1",
        (device_id, CAL_PARAMETER[sensor])).fetchone()
    return row[0] if row else None


def _point(r: Row) -> dict:
    """One bench row for points_json: unchanged, plus the schema's keys."""
    d = dict(r.raw, _line=r.line, ref=r.reference, temp_c=r.sample_temp_c)
    d["reading_c" if r.sensor == "temperature" else "volts"] = r.value
    return d


def validation_mae(res: Result) -> float | None:
    if res.sensor == "turbidity":
        return None
    mae = res.metrics.get("mae")
    return None if mae is None or not math.isfinite(mae) else float(mae)


def performed_by(res: Result) -> str:
    operator = ", ".join(sorted({r.raw["operator"] for r in res.rows}))
    witness = ", ".join(sorted({r.raw["witness"] for r in res.rows}))
    return f"{operator} (witness: {witness})"


def save(conn, device_id: str, res: Result) -> int:
    """Store an ACCEPTED calibration in device_calibration; returns cal_id."""
    from psycopg.types.json import Jsonb

    if not res.accepted:
        raise ValueError("only accepted calibrations go to device_calibration")
    coeffs = dict(res.coefficients, method=res.method,
                  checks=_jsonable(res.metrics))
    row = conn.execute(
        "INSERT INTO device_calibration (device_id, parameter, points_json, "
        "coeffs_json, performed_at, performed_by, validation_mae, valid_until) "
        "VALUES (%s,%s,%s,%s,%s,%s,%s,%s) RETURNING cal_id",
        (device_id, CAL_PARAMETER[res.sensor],
         Jsonb(_jsonable([_point(r) for r in res.rows])), Jsonb(coeffs),
         res.calibrated_at, performed_by(res), validation_mae(res),
         res.expires_at)).fetchone()
    return int(row[0])


def write_log(device_id: str, res: Result, cal_id: int | None,
              log_dir: Path = LOG_DIR) -> Path:
    """Local record of every run, accepted or not (data/ is never committed)."""
    import json

    kind = "drift_check" if res.accepted is None else "calibration"
    status = {True: "accepted", False: "rejected", None: "drift"}[res.accepted]
    log_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().astimezone().strftime("%Y%m%dT%H%M%S%f")
    path = log_dir / f"{stamp}_{device_id}_{res.sensor}_{status}.json"
    path.write_text(json.dumps(_jsonable({
        "device_id": device_id, "sensor": res.sensor, "kind": kind,
        "status": status, "cal_id": cal_id, "method": res.method,
        "calibrated_at": res.calibrated_at.isoformat(),
        "coefficients": res.coefficients, "metrics": res.metrics,
        "messages": res.messages, "points": [_point(r) for r in res.rows],
    }), indent=2, default=str), encoding="utf-8")
    return path


def _jsonable(obj):
    if isinstance(obj, float) and (math.isnan(obj) or math.isinf(obj)):
        return None
    if isinstance(obj, dict):
        return {k: _jsonable(v) for k, v in obj.items()}
    if isinstance(obj, list):
        return [_jsonable(v) for v in obj]
    return obj


# ---------------------------------------------------------------------------
# Plots
# ---------------------------------------------------------------------------
def plot(res: Result, device_id: str, out_dir: Path) -> Path | None:
    import matplotlib

    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    out_dir.mkdir(parents=True, exist_ok=True)
    stamp = res.calibrated_at.strftime("%Y%m%d_%H%M")
    path = out_dir / f"{device_id}_{res.sensor}_{stamp}.png"
    fig, ax = plt.subplots(figsize=(6.4, 4.2), dpi=120)
    status = {True: "ACCEPTED", False: "REJECTED", None: "drift check"}[res.accepted]
    if res.plot_kind == "levels":
        levels = res.metrics.get("levels", [])
        names = [lev["level"] for lev in levels]
        for i, name in enumerate(names):
            vals = [r.value for r in res.rows
                    if r.role == "level" and r.step == name]
            ax.scatter([i] * len(vals), vals, s=14, color="#2a6f97", alpha=0.7)
        ax.plot(range(len(names)), [lev["mean_v"] for lev in levels],
                color="#2a6f97", marker="o")
        ax.set_xticks(range(len(names)), names)
        ax.set_xlabel("level (clearest first)")
        ax.set_ylabel("v_turb at the ADC pin (V)")
        ax.set_title(f"{device_id} turbidity response: {status}")
    elif res.comparisons:
        ref = [c["reference"] for c in res.comparisons]
        sen = [c["sensor"] for c in res.comparisons]
        mean = [(a + b) / 2 for a, b in zip(ref, sen)]
        if res.plot_kind == "relative":
            diff = [100.0 * (b - a) / a for a, b in zip(ref, sen)]
            limit = EC_MAX_REL_ERROR * 100
            ax.set_ylabel("sensor minus reference (% of reference)")
        else:
            diff = [b - a for a, b in zip(ref, sen)]
            limit = {"temperature": TEMP_MAX_ERROR_C,
                     "ph": PH_MAX_CHECK_ERROR}.get(res.sensor)
            unit = {"temperature": "C", "ph": "pH"}.get(res.sensor, "")
            ax.set_ylabel(f"sensor minus reference ({unit})")
        ax.scatter(mean, diff, color="#2a6f97", zorder=3)
        for x, y, c in zip(mean, diff, res.comparisons):
            ax.annotate(c["step"], (x, y), fontsize=7, xytext=(3, 3),
                        textcoords="offset points")
        bias = statistics.fmean(diff)
        ax.axhline(bias, color="#2a6f97", linestyle="--", linewidth=1,
                   label=f"bias {bias:+.3f}")
        ax.axhline(0, color="#888", linewidth=0.8)
        if limit:
            ax.axhspan(-limit, limit, color="#cfe8cf", alpha=0.5,
                       label=f"acceptance +/-{limit:g}")
        ax.set_xlabel("mean of sensor and reference")
        ax.legend(fontsize=8)
        ax.set_title(f"{device_id} {res.sensor} agreement (n={len(diff)}): "
                     f"{status}")
    else:
        plt.close(fig)
        return None
    fig.text(0.01, 0.01, "Measured (sensor) vs reference instrument. "
             + METHOD_VERSION, fontsize=6, color="#555")
    fig.tight_layout()
    fig.savefig(path)
    plt.close(fig)
    return path


# ---------------------------------------------------------------------------
# Command line
# ---------------------------------------------------------------------------
TEMPLATE_ROWS = [
    # sensor, role, step, reference_unit, reference_source
    ("temperature", "point", "ice slurry", "C", "reference thermometer"),
    ("temperature", "point", "room water about 25 C", "C", "reference thermometer"),
    ("temperature", "point", "warm water about 40 C", "C", "reference thermometer"),
    ("ph", "fit", "buffer 6.86", "pH", "buffer label value at sample temp"),
    ("ph", "fit", "buffer 4.01", "pH", "buffer label value at sample temp"),
    ("ph", "check", "buffer 9.18", "pH", "buffer label value at sample temp"),
    ("ec", "fit", "1413 standard", "uS/cm", "standard bottle label"),
    ("ec", "check", "84 standard", "uS/cm", "standard bottle label"),
    ("ec", "check", "1413 diluted 1:1", "uS/cm", "lab EC meter"),
    ("ec", "check", "1413 diluted 1:3", "uS/cm", "lab EC meter"),
    ("ec", "check", "tap water", "uS/cm", "lab EC meter"),
]
TURB_LEVELS = ["clear", "level 1", "level 2", "level 3"]


def template(device_id: str) -> str:
    buf = io.StringIO()
    w = csv.writer(buf, lineterminator="\n")
    w.writerow(COLUMNS)
    for sensor, role, step, unit, source in TEMPLATE_ROWS:
        w.writerow([device_id, sensor, role, step, "", unit, source, "",
                    RAW_UNIT[sensor], "", "", "", "", ""])
    for level in TURB_LEVELS:
        for _ in range(TURB_TARGET_REPEATS):
            w.writerow([device_id, "turbidity", "level", level, "", "", "",
                        "", "V", "", "", "", "", ""])
    return buf.getvalue()


def run(args) -> int:
    try:
        rows = read_sheet(args.sheet, args.tz)
    except SheetError as e:
        print(f"ERROR: {e}", file=sys.stderr)
        return 2
    device_id = rows[0].device_id
    conn = None if args.dry_run else _connect()
    try:
        first_slope = first_accepted_ph_slope(conn, device_id) if conn else None
        results: list[Result] = []
        fitted: dict[str, dict] = {}
        by_sensor = {s: [r for r in rows if r.sensor == s] for s in SENSORS}
        calibrators = {
            "temperature": calibrate_temperature,
            "ph": lambda rs: calibrate_ph(rs, first_slope),
            "ec": calibrate_ec,
            "turbidity": calibrate_turbidity,
        }
        for sensor in SENSORS:
            srows = [r for r in by_sensor[sensor] if not r.role.startswith("drift")]
            if srows:
                res = calibrators[sensor](srows)
                results.append(res)
                if res.accepted:
                    fitted[sensor] = res.coefficients
        for sensor in SENSORS:
            coeffs = fitted.get(sensor)
            if coeffs is None and conn:
                coeffs = latest_accepted_coeffs(conn, device_id, sensor)
            d = drift_check(sensor, by_sensor[sensor], coeffs)
            if d:
                results.append(d)

        print(f"Calibration for {device_id} ({METHOD_VERSION})")
        for res in results:
            status = {True: "ACCEPTED", False: "REJECTED", None: "DRIFT"}[res.accepted]
            print(f"\n== {res.sensor}: {status} ==")
            for m in res.messages:
                print(f"  {m}")
            met = {k: v for k, v in res.metrics.items()
                   if k in ("n", "bias", "mae", "rmse", "max_abs_error")}
            if met.get("n"):
                print("  metrics: " + ", ".join(
                    f"{k}={v:.4f}" if isinstance(v, float) else f"{k}={v}"
                    for k, v in met.items()))
            if args.plots:
                p = plot(res, device_id, Path(args.plots))
                if p:
                    print(f"  plot: {p}")
            cid = None
            if conn and res.accepted:
                cid = save(conn, device_id, res)
                print(f"  saved: device_calibration.cal_id={cid}")
            elif conn and res.accepted is False:
                print("  not saved to device_calibration (rejected)")
            if not args.dry_run:
                print(f"  log: {write_log(device_id, res, cid, Path(args.log_dir))}")
        if conn:
            conn.commit()
        cmds = [c for res in results for c in res.serial_commands()]
        print("\nSerial commands for the node (type them in the serial "
              "monitor, 115200 baud):")
        if cmds:
            for c in cmds:
                print(f"  {c}")
            day = max(r.taken_at for r in rows).date().isoformat()
            print(f"  CAL DATE {day}")
            print("  CAL SHOW")
        elif all(r.accepted is None for r in results):
            print("  (none: this sheet holds drift checks only)")
        else:
            print("  (none: no sensor was accepted)")
        if args.dry_run:
            print("\nDRY RUN: nothing was saved to the database.")
        return 0 if all(r.accepted is not False for r in results) else 1
    finally:
        if conn:
            conn.close()


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="python -m aqua.calibration",
                                description=__doc__.split("\n\n")[0])
    sub = p.add_subparsers(dest="cmd", required=True)
    t = sub.add_parser("template", help="print a blank bench sheet CSV")
    t.add_argument("--device", default="node-01")
    r = sub.add_parser("run", help="compute, check and save a calibration")
    r.add_argument("sheet")
    r.add_argument("--dry-run", action="store_true",
                   help="compute and print only; no database")
    r.add_argument("--plots", help="folder for agreement plots (PNG)")
    r.add_argument("--tz", default="Asia/Kolkata",
                   help="time zone of taken_at values without one")
    r.add_argument("--log-dir", default=str(LOG_DIR),
                   help="folder for the local log of every run")
    args = p.parse_args(argv)
    if args.cmd == "template":
        sys.stdout.write(template(args.device))
        return 0
    return run(args)


if __name__ == "__main__":
    sys.exit(main())
