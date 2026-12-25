"""E6 (report 9.1, 9.4, 9.5): does the node's water look like the training data, and does the live
class agree with lab grab samples?

Owner: Member 2 (ML). Reads the database only (writes nothing to it). Needs DATABASE_URL and an
E2-live run in model_run (python -m ml.train_live).

  python -m ml.e6_shift --template data/grab_samples.csv      # empty CSV for the lab results
  python -m ml.e6_shift --grab data/grab_samples.csv --since 2026-12-01T00:00+05:30

The schema has no table for lab grab samples, and `sample` stores a date without a time, so
grab samples come from a CSV (columns below, named like the `sample` table).

Rules fixed here, before seeing results:
  * Node readings: same quality-flag rule as the live model (aqua.features.blocking_flags).
    Simulator rows, deliberate test events and maintenance periods are left out and counted.
  * "Same hour": same clock hour in Asia/Kolkata. If several 15-minute windows fall in it, the one
    whose middle is nearest the sampling time is used, even if it is out of range.
"""
import argparse
import math
import os
import sys
from collections import Counter
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd
from scipy.stats import ks_2samp

from aqua import config
from aqua import features as fx
from aqua.wqi import DEFAULT_METHOD, compute_wqi_frame
from ml import experiments as ex
from ml.train_live import EXPERIMENT

HOUR_ZONE = ZoneInfo("Asia/Kolkata")
Z95 = 1.959963984540054
QUANTILES = {"min": 0, "p01": .01, "p05": .05, "p25": .25, "p50": .5,
             "p75": .75, "p95": .95, "p99": .99, "max": 1}
GRAB_REQUIRED = ["grab_id", "device_id", "taken_at", "ph", "do_mg_l", "bod_mg_l",
                 "nitrate_mg_l", "fecal_coliform"]
GRAB_OPTIONAL = ["tds_mg_l", "temp_c", "ec_us_cm", "turbidity_ntu"]


class E6Error(RuntimeError):
    pass


# ------------------------------------------------------------------ statistics
def wilson(k: int, n: int, z: float = Z95):
    """95% Wilson score interval for k successes out of n. (nan, nan) when n = 0."""
    if n == 0:
        return math.nan, math.nan
    p, z2 = k / n, z * z
    centre = (p + z2 / (2 * n)) / (1 + z2 / n)
    half = z * math.sqrt(p * (1 - p) / n + z2 / (4 * n * n)) / (1 + z2 / n)
    return max(0.0, centre - half), min(1.0, centre + half)


def quantile_table(sets: dict, features: list) -> pd.DataFrame:
    """sets: {name: DataFrame}. One row per feature and dataset."""
    rows = []
    for f in features:
        for name, df in sets.items():
            v = df[f].dropna().astype(float)
            row = {"feature": f, "dataset": name, "n": len(v)}
            row.update({k: (float(v.quantile(q)) if len(v) else math.nan)
                        for k, q in QUANTILES.items()})
            rows.append(row)
    return pd.DataFrame(rows)


def ks_table(train: pd.DataFrame, node_sets: dict, features: list) -> pd.DataFrame:
    rows = []
    for level, node in node_sets.items():
        for f in features:
            a, b = train[f].dropna().astype(float), node[f].dropna().astype(float)
            r = ks_2samp(a, b) if len(a) and len(b) else None
            rows.append({"feature": f, "node_level": level, "n_train": len(a), "n_node": len(b),
                         "ks_d": float(r.statistic) if r else math.nan,
                         "p_value": float(r.pvalue) if r else math.nan,
                         "status": "computed" if r else "not computed: no data on one side"})
    return pd.DataFrame(rows)


def outside_table(node_sets: dict, ranges: dict) -> pd.DataFrame:
    """Against the 1st-99th percentile ranges stored with the model (limits count as inside)."""
    rows = []
    for level, node in node_sets.items():
        def add(feature, n, below, above, out, lo=math.nan, hi=math.nan):
            rows.append({"feature": feature, "node_level": level, "train_p01": lo, "train_p99": hi,
                         "n": n, "n_below": below, "n_above": above, "n_outside": out,
                         "share_outside": out / n if n else math.nan})
        any_out = pd.Series(False, index=node.index)
        complete = node[list(ranges)].notna().all(axis=1)
        for f, (lo, hi) in ranges.items():
            v = node[f].astype(float)
            below, above = v < lo, v > hi
            any_out |= below | above
            add(f, int(v.notna().sum()), int(below.sum()), int(above.sum()),
                int((below | above).sum()), lo, hi)
        add("any_feature", int(complete.sum()), None, None, int((any_out & complete).sum()))
    return pd.DataFrame(rows)


# ------------------------------------------------------------------ model and training rows
def load_run(con, run_id=None):
    row = con.execute(
        "SELECT run_id, metrics_json FROM model_run WHERE experiment = %s AND metrics_json ? "
        "'bundle_format' AND (%s::bigint IS NULL OR run_id = %s) ORDER BY run_id DESC LIMIT 1",
        (EXPERIMENT, run_id, run_id)).fetchone()
    if row is None:
        raise E6Error("no E2-live run in model_run. Run: python -m ml.train_live")
    return row[0], row[1]


def training_rows(con, meta: dict) -> pd.DataFrame:
    """Rebuild the rows ml.train_live used, and stop if the database has changed since."""
    samples, stations, context = ex.load_tables(con, meta["method_version"])
    if samples.empty:
        raise E6Error(f"no wqi_result rows for method_version {meta['method_version']}")
    cpcb = ex.split_sources(ex.assemble(samples, stations, context))[0]
    feats = meta["features"]
    df = cpcb[cpcb[feats].notna().all(axis=1)].reset_index(drop=True)
    same = len(df) == meta["n_rows"] and all(
        np.allclose([df[f].quantile(p / 100) for p in fx.RANGE_PERCENTILES], meta["ranges"][f])
        for f in feats)
    if not same:
        raise E6Error(f"training data changed since this run ({len(df)} rows now, "
                      f"{meta['n_rows']} then). Retrain, then run E6 again.")
    return df


# ------------------------------------------------------------------ node data
def _aware(text: str) -> datetime:
    t = datetime.fromisoformat(str(text).strip())
    if t.tzinfo is None:
        raise E6Error(f"time '{text}' has no UTC offset. Write e.g. 2026-12-07T10:20+05:30")
    return t


def _intervals(con, table, device):
    end = "coalesce(ts_end, 'infinity'::timestamptz)"
    # text table names below come only from this file
    rows = con.execute(f"SELECT ts_start, CASE WHEN {end} = 'infinity' THEN now() ELSE {end} END "
                       f"FROM {table} WHERE device_id = %s", (device,)).fetchall()
    return [(a, b) for a, b in rows]


def _inside(ts, intervals) -> bool:
    return any(a <= ts <= b for a, b in intervals)


def node_data(con, device, features, since=None, until=None, allow_synthetic=False):
    """(usable readings, 15-minute medians, exclusion counts)."""
    columns = ", ".join(fx.LIVE_COLUMN[f] for f in features)
    rows = con.execute(
        f"SELECT ts_device, fw_version, quality_flags, {columns} FROM sensor_reading "
        "WHERE device_id = %s AND (%s::timestamptz IS NULL OR ts_device >= %s) "
        "AND (%s::timestamptz IS NULL OR ts_device < %s) ORDER BY ts_device",
        (device, since, since, until, until)).fetchall()
    tests, maintenance = (_intervals(con, t, device)
                          for t in ("test_event_log", "device_maintenance"))
    counts, flags_seen, kept = Counter(), Counter(), []
    for ts, fw, flags, *values in rows:
        blocking = fx.blocking_flags(flags, features)
        if not allow_synthetic and (fw or "").startswith(config.SIM_FW_PREFIX):
            counts["simulator row"] += 1
        elif _inside(ts, tests):
            counts["deliberate test event"] += 1
        elif _inside(ts, maintenance):
            counts["maintenance period"] += 1
        elif blocking:
            counts["quality flag"] += 1
            flags_seen.update(blocking)
        else:
            kept.append({"ts_device": ts, **{fx.LIVE_COLUMN[f]: v for f, v in zip(features, values)}})

    readings = pd.DataFrame([{f: r[fx.LIVE_COLUMN[f]] for f in features} for r in kept],
                            columns=features, dtype=float)
    windows = {}
    for r in kept:
        windows.setdefault(fx.window_start(r["ts_device"]), []).append(r)
    medians = [m for w in windows.values() if (m := fx.window_median(w, features))]
    medians = pd.DataFrame(medians, columns=features, dtype=float)

    exclusions = [("readings in the chosen period", len(rows))]
    exclusions += [(f"excluded: {k}", counts[k]) for k in
                   ("simulator row", "deliberate test event", "maintenance period", "quality flag")]
    exclusions += [(f"  flag {k} (a reading can have several)", v)
                   for k, v in sorted(flags_seen.items())]
    exclusions += [("readings used", len(kept))]
    exclusions += [(f"used readings with no {f} value", int(readings[f].isna().sum()))
                   for f in features]
    exclusions += [("15-minute windows with a used reading", len(windows)),
                   (f"windows with fewer than {fx.MIN_READINGS} complete readings (left out)",
                    len(windows) - len(medians))]
    return readings, medians, pd.DataFrame(exclusions, columns=["item", "n"])


# ------------------------------------------------------------------ lab grab samples
def read_grab(path, device) -> tuple:
    """(rows for this device, number of rows for other devices)."""
    df = pd.read_csv(path, dtype=str, skipinitialspace=True)
    missing = [c for c in GRAB_REQUIRED if c not in df.columns]
    if missing:
        raise E6Error(f"{path}: missing columns {missing}")
    for c in GRAB_OPTIONAL:
        if c not in df.columns:
            df[c] = np.nan
    for c in ("grab_id", "device_id", "taken_at"):
        if df[c].isna().any():
            raise E6Error(f"{path}: blank {c}")
    if df["grab_id"].duplicated().any():
        raise E6Error(f"{path}: repeated grab_id")
    for c in GRAB_REQUIRED[3:] + GRAB_OPTIONAL:
        bad = df[c].notna() & pd.to_numeric(df[c], errors="coerce").isna()
        if bad.any():
            raise E6Error(f"{path}: {c} is not a number: {df.loc[bad, c].tolist()}. Leave a value "
                          "blank if not measured; agree a rule for '<' or 'BDL' results first.")
        df[c] = pd.to_numeric(df[c])
    df["taken_at"] = pd.Series([_aware(t) for t in df["taken_at"]], index=df.index, dtype=object)
    mine = df[df["device_id"] == device].reset_index(drop=True)
    return mine, len(df) - len(mine)


def live_predictions(con, device, run_id, allow_synthetic=False) -> list:
    rows = con.execute(
        "SELECT r.ts_device, r.fw_version, p.pred_class, p.pred_proba, p.ood_flag "
        "FROM live_prediction p JOIN sensor_reading r USING (reading_id) "
        "WHERE r.device_id = %s AND p.run_id = %s ORDER BY r.ts_device",
        (device, run_id)).fetchall()
    return [{"start": fx.window_start(ts), "pred_class": cls, "pred_proba": proba, "ood": ood}
            for ts, fw, cls, proba, ood in rows
            if allow_synthetic or not (fw or "").startswith(config.SIM_FW_PREFIX)]


def _hour(t: datetime) -> datetime:
    return t.astimezone(HOUR_ZONE).replace(minute=0, second=0, microsecond=0)


def match_grab(grab, predictions, target, tests=(), maintenance=(), method=DEFAULT_METHOD):
    """One row per grab sample, matched or not, with the reason."""
    columns = ["grab_id", "taken_at", "wqi", "reference_status", "reference_class", "params_used",
               "live_status", "window_start", "gap_minutes", "live_class", "live_score",
               "maintenance_overlap", "compared", "agree"]
    if grab.empty:
        return pd.DataFrame(columns=columns)
    ref = compute_wqi_frame(grab.assign(sample_id=grab["grab_id"]), method)
    width = timedelta(minutes=fx.WINDOW_MIN)
    out = []
    for g, r in zip(grab.to_dict("records"), ref.to_dict("records")):
        taken = g["taken_at"]
        cls = None
        if r["status"] == "ok":
            cls = r["band"]
            if target == "binary":
                cls = ex.ACCEPTABLE if cls in ex.ACCEPTABLE_BANDS else ex.POOR_OR_WORSE
        row = dict.fromkeys(columns)
        row.update(grab_id=g["grab_id"], taken_at=taken.isoformat(), wqi=r["wqi"],
                   reference_status=r["status"], reference_class=cls,
                   params_used="+".join(r["params_used"]), maintenance_overlap=False,
                   live_status="no prediction in the same hour")
        same = [p for p in predictions if _hour(p["start"]) == _hour(taken)]
        if same:
            p = min(same, key=lambda p: (abs(p["start"] + width / 2 - taken), p["start"]))
            start, end = p["start"], p["start"] + width
            overlaps = lambda spans: any(a < end and b >= start for a, b in spans)
            row.update(window_start=start.astimezone(HOUR_ZONE).isoformat(),
                       gap_minutes=round(abs((start + width / 2 - taken).total_seconds()) / 60, 1),
                       maintenance_overlap=overlaps(maintenance))
            if overlaps(tests):
                row["live_status"] = "window overlaps a deliberate test"
            elif p["ood"] or p["pred_class"] is None:
                row["live_status"] = "out of range (no class shown)"
            else:
                row.update(live_status="ok", live_class=p["pred_class"],
                           live_score=p["pred_proba"])
        row["compared"] = row["live_status"] == "ok" and cls is not None
        row["agree"] = bool(row["live_class"] == cls) if row["compared"] else None
        out.append(row)
    return pd.DataFrame(out, columns=columns)


def class_tables(matches: pd.DataFrame, labels: list):
    """(cross table in long form, agreement table), each with Wilson 95% intervals."""
    done = matches[matches["compared"] == True]                       # noqa: E712
    def share(k, n):
        lo, hi = wilson(k, n)
        return {"share": k / n if n else math.nan, "wilson_low": lo, "wilson_high": hi}

    cross = []
    for ref in labels:
        row = done[done["reference_class"] == ref]
        for live in labels:
            k = int((row["live_class"] == live).sum())
            cross.append({"reference_class": ref, "live_class": live, "count": k,
                          "n_reference": len(row), **share(k, len(row))})
    agree = []
    for name, part in [("all compared samples", done)] + [
            (f"reference = {l}", done[done["reference_class"] == l]) for l in labels]:
        k = int((part["agree"] == True).sum())                        # noqa: E712
        agree.append({"subset": name, "n_agree": k, "n": len(part), **share(k, len(part))})
    top = int(done["reference_class"].value_counts().max()) if len(done) else 0
    agree.append({"subset": "for comparison: always guess the commonest reference class",
                  "n_agree": top, "n": len(done), **share(top, len(done))})
    return pd.DataFrame(cross), pd.DataFrame(agree)


# ------------------------------------------------------------------ report
def markdown_table(df: pd.DataFrame) -> str:
    if df.empty:
        return "_No rows (n = 0)._"

    def cell(column, v):
        if v is None or (isinstance(v, float) and math.isnan(v)):
            return "-"
        if isinstance(v, (float, np.floating)):
            if column == "p_value":
                return f"{v:.3g}"
            if float(v).is_integer() and column.startswith("n"):
                return str(int(v))
            return f"{v:.3f}"
        return str(v).replace("|", "/")

    lines = ["| " + " | ".join(df.columns) + " |", "|" + "---|" * len(df.columns)]
    lines += ["| " + " | ".join(cell(c, v) for c, v in zip(df.columns, row)) + " |"
              for row in df.itertuples(index=False, name=None)]
    return "\n".join(lines)


NOTES = {
    "quantiles": "Training = CPCB event rows used by E2-live. Node readings = one per minute; "
                 "node windows = 15-minute medians (what the model sees).",
    "ks": "D is the largest gap between the two cumulative distributions (0 to 1). The p-value "
          "assumes independent samples. Neighbouring node values are strongly related, so the "
          "p-value is too small: read D, not p.",
    "outside_range": "About 2% of training values lie outside their own 1st-99th range by "
                     "construction (less with tied values). This is the range guard only.",
    "guard": "All stored predictions of this run in the chosen period (range and joint guards).",
    "grab_matches": "Every grab sample for the device is listed, matched or not.",
    "class_table": "share = count / n_reference, with a Wilson 95% interval. With this few "
                   "samples this illustrates agreement; it does not estimate performance "
                   "(report 9.5).",
    "agreement": "Out-of-range, unmatched and unscored samples are NOT in these counts; see "
                 "the sample list.",
}
TITLES = {"exclusions": "Data used and left out", "quantiles": "1. Quantiles",
          "ks": "2. Two-sample Kolmogorov-Smirnov", "outside_range": "3. Outside the training "
          "1st-99th percentile range", "guard": "Live guard flags", "grab_matches":
          "4a. Grab samples", "class_table": "4b. Lab reference class vs live class",
          "agreement": "4c. Agreement"}


def build(con, device="node-01", run_id=None, grab_path=None, since=None, until=None,
          allow_synthetic=False):
    """(header lines, {name: DataFrame}). All reading, no writing."""
    run_id, meta = load_run(con, run_id)
    feats, target = meta["features"], meta["target"]
    if meta["method_version"] != DEFAULT_METHOD.version:
        raise E6Error(f"run {run_id} was trained with WQI {meta['method_version']}, the code is "
                      f"now {DEFAULT_METHOD.version}. Retrain first.")
    train = training_rows(con, meta)
    readings, medians, exclusions = node_data(con, device, feats, since, until, allow_synthetic)
    node_sets = {"readings": readings, "windows": medians}
    predictions = live_predictions(con, device, run_id, allow_synthetic)
    period = [p for p in predictions if (since is None or p["start"] >= fx.window_start(since))
              and (until is None or p["start"] < until)]
    n_ood = sum(p["ood"] for p in period)

    grab, other = (read_grab(grab_path, device) if grab_path
                   else (pd.DataFrame(columns=GRAB_REQUIRED + GRAB_OPTIONAL), 0))
    matches = match_grab(grab, predictions, target,
                         _intervals(con, "test_event_log", device),
                         _intervals(con, "device_maintenance", device))
    cross, agreement = class_tables(matches, ex.TARGETS[target][1])

    tables = {
        "exclusions": exclusions,
        "quantiles": quantile_table({"training": train, "node readings": readings,
                                     "node windows": medians}, feats),
        "ks": ks_table(train, node_sets, feats),
        "outside_range": outside_table(node_sets, meta["ranges"]),
        "guard": pd.DataFrame([{"n_predictions": len(period), "n_ood": n_ood,
                                "share_ood": n_ood / len(period) if period else math.nan}]),
        "grab_matches": matches, "class_table": cross, "agreement": agreement,
    }
    head = [
        "# E6: node data against training data, and against lab grab samples", "",
        f"- Generated: {datetime.now(timezone.utc):%Y-%m-%d %H:%M} UTC",
        f"- Device: {device}; period: {since or 'first reading'} to {until or 'latest reading'}",
        f"- Model run {run_id}: features {', '.join(feats)}; target {target}; "
        f"WQI {meta['method_version']}",
        f"- Training rows n = {len(train)} at {train['station_id'].nunique()} stations",
        f"- E2-live beat the majority baseline: {'yes' if meta['beats_majority'] else 'NO'}",
        "- Labels: training and grab values are Measured (lab), node values Measured (sensor), "
        "reference class Derived, live class Predicted",
        "- Screening only: not a WQI, potability or compliance result for the node",
        "- TODO: confirm that CPCB conductivity is in uS/cm and referenced to 25 C "
        "(report open item 8)",
        f"- Grab samples: n = {len(grab)} for this device, {other} for other devices; "
        f"compared n = {int(matches['compared'].sum()) if len(matches) else 0}"
        + ("" if grab_path else " (no --grab file given)"),
    ]
    if allow_synthetic:
        head.insert(2, "**SYNTHETIC DATA ALLOWED (--allow-synthetic). TEST OUTPUT, NOT A RESULT.**")
    return head, tables


def write(head, tables, out_dir) -> Path:
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    text = list(head)
    for name, df in tables.items():
        df.to_csv(out_dir / f"{name}.csv", index=False)
        text += ["", f"## {TITLES[name]}", ""]
        if name in NOTES:
            text += [NOTES[name], ""]
        text.append(markdown_table(df))
    path = out_dir / "e6_shift.md"
    path.write_text("\n".join(text) + "\n", encoding="utf-8")
    return path


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="E6: domain shift and grab-sample agreement")
    ap.add_argument("--grab", help="CSV of lab grab samples")
    ap.add_argument("--template", help="write an empty grab CSV here and stop")
    ap.add_argument("--device", default=config.DEVICE_ID)
    ap.add_argument("--run-id", type=int, help="default: newest E2-live run")
    ap.add_argument("--since", help="start of node deployment, ISO time with offset")
    ap.add_argument("--until", help="end (not included), ISO time with offset")
    ap.add_argument("--out", default="data/e6")
    ap.add_argument("--allow-synthetic", action="store_true", help="testing only")
    args = ap.parse_args(argv)
    try:
        if args.template:
            path = Path(args.template)
            if path.exists():
                raise E6Error(f"{path} exists; not overwriting it")
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(",".join(GRAB_REQUIRED + GRAB_OPTIONAL) + "\n", encoding="utf-8")
            print(f"wrote {path}")
            return 0
        from dotenv import find_dotenv, load_dotenv
        load_dotenv(find_dotenv(usecwd=True))
        since = _aware(args.since) if args.since else None
        until = _aware(args.until) if args.until else None
        import psycopg
        with psycopg.connect(config.database_url()) as con:
            con.read_only = True
            head, tables = build(con, args.device, args.run_id, args.grab, since, until,
                                 args.allow_synthetic)
        path = write(head, tables, args.out)
        print("\n".join(head[2:]))
        print(f"wrote {path} and {len(tables)} CSV files in {path.parent}")
        return 0
    except (E6Error, RuntimeError, OSError, ValueError) as e:
        print(f"ERROR: {e}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
