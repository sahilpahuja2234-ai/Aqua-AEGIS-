"""E7: score anomaly detection (sensor_event) against the logged injections (test_event_log).

Report section 9.6. Owner: agree between Member 1 (data) and Member 2 (ML).

  python -m ml.e7_score --baseline-start "2026-12-08 18:00+05:30" --baseline-hours 48
  python -m ml.e7_score ... --synthetic        simulator events only (testing the pipeline)
  python -m ml.e7_score ... --log-db           also write one model_run row (experiment E7)

Run `python -m workers.monitor --once --lookback-minutes N` first if the monitor was not
running during the tests: no sensor_event rows means nothing can be detected.

DEFINITIONS (say these in the viva)
  alarm time   time stamp of the reading that completed a detection (for the z-score the 3rd
               reading in a row; for Isolation Forest the end of its first 5-minute bin)
  detected     an unsuppressed alarm with  start <= alarm time <= end + grace  of the injection.
               grace is 0 by default: `end` is logged when rinsing starts, so later alarms can
               be caused by the rinsing. Grace never reaches into the next logged event.
  latency      alarm time - injection start, for detected injections only.
               p90 is nearest-rank: an observed value, not interpolated.
  false alarm  one episode that starts in the clean baseline. An episode is all of a method's
               alarms (any parameter) that are within 10 minutes of each other.
               per day = episodes / (baseline readings outside maintenance / 1440)
  handling     not an injection. Passes if no UNSUPPRESSED alarm falls inside it.
  ensemble     any of the methods that ran.
Offline and screening_change events are not anomaly detections and are ignored.
"""
import argparse
import csv
import json
import math
import sys
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from statistics import median

import psycopg
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from aqua import config
from workers import monitor

METHODS = {"rule": "rule_only", "mad_zscore": "z_score", "isolation_forest": "isolation_forest"}
KINDS = ("spike", "step", "flatline", "range")          # anomaly kinds written by the monitor
# our mapping, from the "Expected sensor change" column of the 4E run sheet
EXPECTED = {"salt": "ec_us_cm_25c", "acid": "ph", "base": "ph", "mud": "turbidity_ntu",
            "warm_water": "temp_c"}
REPORT_MIN_INJECTIONS = 12                              # report 9.6
LIVE_LIMIT_S = 180   # our choice: monitor saw the reading within this -> "live" latency is valid


@dataclass(frozen=True)
class Alarm:
    method: str                  # a value of METHODS
    parameter: str | None
    time: datetime               # alarm time
    until: datetime              # last reading covered by the (merged) event
    suppressed: bool
    detected_at: datetime | None = None      # wall clock when the monitor wrote it


@dataclass(frozen=True)
class Event:
    test_id: int
    kind: str
    start: datetime
    end: datetime


def to_alarm(row):
    """sensor_event row -> Alarm."""
    details = row["details"] or {}
    end = row["ts_end"] or row["ts_start"]
    if "detected_reading_ts" in details:                # set by rule and z-score events
        time = datetime.fromisoformat(details["detected_reading_ts"])
    elif row["method"] == "isolation_forest":
        time = row["ts_start"] + timedelta(minutes=details.get("bin_minutes",
                                                               config.ISOFOREST_BIN_MIN))
    else:
        time = end
    seen = details.get("detected_at")
    return Alarm(METHODS[row["method"]], row["parameter"], time, max(end, time),
                 bool(details.get("suppressed")), datetime.fromisoformat(seen) if seen else None)


def windows(events, grace):
    """{test_id: last alarm time that still counts}. Never reaches the next event's start."""
    ordered = sorted(events, key=lambda e: e.start)
    out = {}
    for i, e in enumerate(ordered):
        last = e.end + grace
        if i + 1 < len(ordered):
            last = min(last, ordered[i + 1].start - timedelta(microseconds=1))
        out[e.test_id] = max(last, e.end)
    return out


def nearest_rank(values, share):
    ordered = sorted(values)
    return ordered[math.ceil(share * len(ordered)) - 1] if ordered else None


def match(event, last, alarms):
    """What one method's alarms did during one logged event."""
    inside = sorted((a for a in alarms if event.start <= a.time <= last), key=lambda a: a.time)
    loud = [a for a in inside if not a.suppressed]
    first = loud[0] if loud else None
    expected = [a for a in loud if a.parameter == EXPECTED.get(event.kind)]
    live = None
    if first and first.detected_at and \
            (first.detected_at - first.time).total_seconds() <= LIVE_LIMIT_S:
        live = (first.detected_at - event.start).total_seconds()
    return {"detected": first is not None,
            "latency_s": (first.time - event.start).total_seconds() if first else None,
            "live_latency_s": live,
            "expected_parameter": bool(expected),
            "already_alarming": any(a.time < event.start <= a.until and not a.suppressed
                                    for a in alarms),
            "unsuppressed": len(loud),
            "suppressed": len(inside) - len(loud)}


def episodes(alarms):
    """Merge one method's unsuppressed alarms that are within EVENT_MERGE_MIN. -> [start, end]."""
    gap, out = timedelta(minutes=config.EVENT_MERGE_MIN), []
    for a in sorted((a for a in alarms if not a.suppressed), key=lambda a: a.time):
        if out and a.time - out[-1][1] <= gap:
            out[-1][1] = max(out[-1][1], a.until)
        else:
            out.append([a.time, a.until])
    return out


def false_alarms(alarms, start, end, reading_times):
    """(episodes starting in [start, end), readings in it, per day or None)."""
    count = sum(start <= first < end for first, _ in episodes(alarms))
    n = sum(start <= t < end for t in reading_times)
    return count, n, (count / (n / 1440) if n else None)


def score(events, alarms, baseline, reading_times, methods, grace=timedelta(0), if_fit_end=None):
    """Pure scoring. baseline = (start, end); reading_times exclude maintenance."""
    start, end = baseline
    for e in events:
        if e.start < end and e.end >= start:
            raise ValueError(f"baseline overlaps logged event #{e.test_id} ({e.kind}): "
                             "a clean baseline has no intervention")
    injections = [e for e in events if e.kind != "handling"]
    handling = [e for e in events if e.kind == "handling"]
    last = windows(events, grace)
    result = {}
    for name in [*methods, "ensemble"]:
        mine = [a for a in alarms if (a.method in methods if name == "ensemble"
                                      else a.method == name)]
        rows = {e.test_id: match(e, last[e.test_id], mine) for e in events}
        hits = [rows[e.test_id] for e in injections if rows[e.test_id]["detected"]]
        latency = [h["latency_s"] for h in hits]
        live = [h["live_latency_s"] for h in hits if h["live_latency_s"] is not None]
        # Isolation Forest cannot alarm on the data it was fitted on: do not count that as clean
        fa_start = start
        if if_fit_end and (name == "isolation_forest"
                           or (name == "ensemble" and "isolation_forest" in methods)):
            fa_start = max(start, if_fit_end)
        count, n, per_day = false_alarms(mine, fa_start, end, reading_times) \
            if fa_start < end else (None, 0, None)
        result[name] = {
            "injections": len(injections),
            "detected": len(hits),
            "detection_rate": len(hits) / len(injections) if injections else None,
            "detected_on_expected_parameter":
                None if name == "isolation_forest"      # it names no parameter
                else sum(rows[e.test_id]["expected_parameter"] for e in injections),
            "median_latency_s": median(latency) if latency else None,
            "p90_latency_s": nearest_rank(latency, 0.9),
            "live_latency_n": len(live),
            "median_live_latency_s": median(live) if live else None,
            "p90_live_latency_s": nearest_rank(live, 0.9),
            "already_alarming": sum(rows[e.test_id]["already_alarming"] for e in injections),
            "false_alarms": count,
            "baseline_readings": n,
            "false_alarms_per_day": per_day,
            "handling_events": len(handling),
            "handling_passed": sum(rows[e.test_id]["unsuppressed"] == 0 for e in handling),
            "handling_suppressed_alarms": sum(rows[e.test_id]["suppressed"] for e in handling),
            "per_event": rows,
        }
    return result


# ---------- database ----------

def load(con, device_id, synthetic):
    """(events, alarms, reading times outside maintenance). Real and simulated never mix."""
    events = [Event(r["test_id"], r["kind"], r["ts_start"], r["ts_end"]) for r in con.execute(
        "SELECT test_id, kind, ts_start, ts_end FROM test_event_log WHERE device_id = %s "
        "AND (coalesce(note, '') LIKE 'simulated%%') = %s ORDER BY ts_start",
        (device_id, synthetic))]
    alarms = [to_alarm(r) for r in con.execute(
        "SELECT ts_start, ts_end, parameter, method, details FROM sensor_event "
        "WHERE device_id = %s AND kind = ANY(%s) AND method = ANY(%s) "
        "AND coalesce((details->>'synthetic')::boolean, false) = %s",
        (device_id, list(KINDS), list(METHODS), synthetic))]
    in_maintenance = monitor.maintenance_check(con, device_id)
    times = [r["ts_device"] for r in con.execute(
        "SELECT ts_device FROM sensor_reading WHERE device_id = %s "
        "AND (coalesce(fw_version, '') LIKE %s) = %s ORDER BY ts_device",
        (device_id, config.SIM_FW_PREFIX + "%", synthetic))]
    return events, alarms, [t for t in times if not in_maintenance(t)]


def log_run(con, metrics):
    return con.execute(
        "INSERT INTO model_run (experiment, feature_set, split_scheme, metrics_json) "
        "VALUES ('E7', 'node anomaly detectors', 'injection test + clean baseline', %s) "
        "RETURNING run_id", (Jsonb(metrics),)).fetchone()["run_id"]


# ---------- output ----------

def _minutes(seconds):
    return "n/a" if seconds is None else f"{seconds / 60:.1f}"


def report(result, methods):
    lines = [f"{'method':<17}{'detected':<14}{'on expected':<13}{'median min':<12}"
             f"{'p90 min':<9}{'false alarms':<14}{'per day':<9}handling ok"]
    for name in [*METHODS.values(), "ensemble"]:
        if name not in result:
            lines.append(f"{name:<17}not run")
            continue
        r = result[name]
        rate = "n/a" if r["detection_rate"] is None else f"{r['detection_rate']:.0%}"
        found = f"{r['detected']}/{r['injections']} ({rate})"
        expected = r["detected_on_expected_parameter"]
        per_day = r["false_alarms_per_day"]
        lines.append(
            f"{name:<17}{found:<14}{'n/a' if expected is None else expected!s:<13}"
            f"{_minutes(r['median_latency_s']):<12}{_minutes(r['p90_latency_s']):<9}"
            f"{'n/a' if r['false_alarms'] is None else r['false_alarms']!s:<14}"
            f"{'n/a' if per_day is None else f'{per_day:.2f}':<9}"
            f"{r['handling_passed']}/{r['handling_events']}")
    for name, r in result.items():
        lines.append(f"{name}: baseline readings {r['baseline_readings']}, injections already "
                     f"alarming at start {r['already_alarming']}, suppressed alarms during "
                     f"handling {r['handling_suppressed_alarms']}, live latency median/p90 "
                     f"{_minutes(r['median_live_latency_s'])}/"
                     f"{_minutes(r['p90_live_latency_s'])} min (n={r['live_latency_n']})")
    return "\n".join(lines)


def write_csv(path, events, result):
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["test_id", "kind", "start", "end", "method", "detected", "latency_s",
                    "expected_parameter", "already_alarming", "unsuppressed", "suppressed"])
        for name, r in result.items():
            for e in events:
                m = r["per_event"][e.test_id]
                w.writerow([e.test_id, e.kind, e.start.isoformat(), e.end.isoformat(), name,
                            *[m[k] for k in ("detected", "latency_s", "expected_parameter",
                                             "already_alarming", "unsuppressed", "suppressed")]])


def _aware(text):
    t = datetime.fromisoformat(text)
    if t.tzinfo is None:
        raise argparse.ArgumentTypeError("add the UTC offset, e.g. 2026-12-08 18:00+05:30")
    return t


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    p.add_argument("--baseline-start", type=_aware, required=True, help="start of the clean data")
    p.add_argument("--baseline-hours", type=float, default=48, help="report 9.6: 48")
    p.add_argument("--grace-min", type=float, default=0, help="minutes after end that count")
    p.add_argument("--device", default=config.DEVICE_ID)
    p.add_argument("--synthetic", action="store_true", help="simulator data only")
    p.add_argument("--out", default="data/e7")
    p.add_argument("--log-db", action="store_true")
    args = p.parse_args(argv)
    from dotenv import find_dotenv, load_dotenv
    load_dotenv(find_dotenv(usecwd=True))
    baseline = (args.baseline_start,
                args.baseline_start + timedelta(hours=args.baseline_hours))
    try:
        with psycopg.connect(config.database_url(), row_factory=dict_row) as con:
            events, alarms, times = load(con, args.device, args.synthetic)
            if not events:
                raise ValueError("no logged events of this kind in test_event_log")
            has_if = any(a.method == "isolation_forest" for a in alarms)
            methods = ["rule_only", "z_score"]
            fit_end = None
            if config.ISOFOREST_ENABLED or has_if:
                methods.append("isolation_forest")
                if config.ISOFOREST_BASELINE_START is None:
                    raise ValueError("Isolation Forest results need ISOFOREST_BASELINE_START in "
                                     "aqua/config.py, to keep fitting data out of false alarms")
                fit_end = config.ISOFOREST_BASELINE_START + \
                    timedelta(hours=config.ISOFOREST_BASELINE_HOURS)
            result = score(events, alarms, baseline, times, methods,
                           timedelta(minutes=args.grace_min), fit_end)
            injections = sum(e.kind != "handling" for e in events)
            notes = list(monitor.warnings())
            if args.synthetic:
                notes.insert(0, "SYNTHETIC data: tests the pipeline, never a result to report")
            if injections < REPORT_MIN_INJECTIONS:
                notes.append(f"{injections} injections; report 9.6 asks for at least "
                             f"{REPORT_MIN_INJECTIONS}")
            if not alarms:
                notes.append("NO detector events at all: did workers.monitor run on this data?")
            expected_readings = args.baseline_hours * 60
            covered = sum(baseline[0] <= t < baseline[1] for t in times)
            if covered < expected_readings:
                notes.append(f"baseline has {covered} of {expected_readings:.0f} readings")
            settings = {"device_id": args.device, "synthetic": args.synthetic,
                        "baseline_start": baseline[0].isoformat(),
                        "baseline_hours": args.baseline_hours, "grace_min": args.grace_min,
                        "z_threshold": config.Z_THRESHOLD,
                        "z_scale_floor": config.Z_SCALE_FLOOR,
                        "rate_limits": config.RATE_LIMITS}
            for note in notes:
                print("NOTE:", note)
            print(report(result, methods))
            out = Path(args.out)
            write_csv(out / "e7_events.csv", events, result)
            summary = {"settings": settings, "notes": notes,
                       "methods": {k: {x: y for x, y in v.items() if x != "per_event"}
                                   for k, v in result.items()}}
            (out / "e7_summary.json").write_text(json.dumps(summary, indent=2), encoding="utf-8")
            if args.log_db:
                print(f"model_run {log_run(con, summary)} written")
            print(f"details: {out / 'e7_events.csv'}  {out / 'e7_summary.json'}")
    except (ValueError, RuntimeError, psycopg.Error) as e:
        print(f"ERROR: {e}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())