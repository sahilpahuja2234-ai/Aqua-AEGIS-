"""Live screening predictions with range and joint guards (report 9.3, 9.4).

Owner: Member 2 (ML). A SCREENING FLAG only: never a WQI, potability or compliance result.
Run:  python -m workers.inference                 every minute until Ctrl-C
      python -m workers.inference --once [--run-id N] [--lookback-hours 168]

Per device, per finished 15-minute window: median of readings with no flag about the model's
features (or CAL_EXPIRED; see aqua.features.blocking_flags) -> one live_prediction,
stored on the window's last reading. Out-of-range or unusual input: ood_flag = true and
pred_class NULL, so no screen can show a class the model has no basis for.
A class that then holds for 3 adjacent windows and differs from the last confirmed one is written
to sensor_event (kind 'screening_change'; details: from, to, direction, suppressed, run_id).
pred_proba comes from class-weighted models: it is a score, not a calibrated probability.
shap_json holds the SHAP values of that window's prediction: ASSOCIATION with the model output,
never cause. It is NULL when ood_flag is set, because there is no class to explain.
"""
import argparse
import sys
import time
from datetime import timedelta

import joblib
import pandas as pd
import psycopg
import sklearn
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from aqua import config
from aqua import features as fx
from ml.experiments import ACCEPTABLE, BAND_ORDER, POOR_OR_WORSE
from ml.explain import Explainer, shap_record
from ml.train_live import BUNDLE_FORMAT, EXPERIMENT
from workers.monitor import maintenance_check

SEVERITY = {ACCEPTABLE: 0, POOR_OR_WORSE: 1, **{b: i for i, b in enumerate(BAND_ORDER)}}


def load_model(con, run_id=None, allow_no_skill=False):
    """(run_id, bundle). Without run_id: the newest E2-live run. joblib files can run code, so
    only load files this team produced."""
    row = con.execute(
        "SELECT run_id, model_path, metrics_json FROM model_run WHERE experiment = %s "
        "AND metrics_json ? 'bundle_format' AND (%s::bigint IS NULL OR run_id = %s) "
        "ORDER BY run_id DESC LIMIT 1", (EXPERIMENT, run_id, run_id)).fetchone()
    if row is None:
        raise RuntimeError("no E2-live model in model_run. Run: python -m ml.train_live")
    if not row["metrics_json"]["beats_majority"] and not allow_no_skill:
        raise RuntimeError(f"run {row['run_id']} did NOT beat the majority baseline, so it is not "
                           "served. --allow-no-skill overrides (for testing the pipeline only).")
    bundle = joblib.load(row["model_path"])
    if bundle["format"] != BUNDLE_FORMAT or bundle["sklearn"] != sklearn.__version__:
        raise RuntimeError("model file was made with another code or scikit-learn version: retrain")
    bundle["explainer"] = Explainer(bundle["pipeline"], bundle.get("background"))   # fails early
    return row["run_id"], bundle


def predict_window(values, bundle):
    """(pred_class, pred_proba, ood reasons)."""
    why = fx.ood_reasons(values, bundle["ranges"], bundle["iso"])
    if why:
        return None, None, why
    pipe = bundle["pipeline"]
    proba = pipe.predict_proba(pd.DataFrame([values])[bundle["features"]])[0]
    best = proba.argmax()
    return str(pipe.classes_[best]), float(proba[best]), why


def explain_window(values, pred_class, bundle):
    """shap_json for one predicted window."""
    row = pd.DataFrame([values])[bundle["features"]]
    contributions, base = bundle["explainer"](row)
    return shap_record(bundle["explainer"], contributions[0], base, row.iloc[0], pred_class)


def predict_device(con, device_id, run_id, bundle, now, lookback):
    """Write predictions for finished windows that have none yet. Returns how many."""
    since = fx.window_start(now - lookback)
    until = fx.window_start(now - timedelta(minutes=fx.GRACE_MIN))   # that window is still filling
    columns = ", ".join(fx.LIVE_COLUMN[f] for f in bundle["features"])   # names from our own map
    rows = con.execute(
        f"SELECT reading_id, ts_device, quality_flags, {columns} FROM sensor_reading "
        "WHERE device_id = %s AND ts_device >= %s AND ts_device < %s "
        "ORDER BY ts_device", (device_id, since, until)).fetchall()
    rows = [r for r in rows if not fx.blocking_flags(r["quality_flags"], bundle["features"])]
    done = {fx.window_start(r["ts_device"]) for r in con.execute(
        "SELECT r.ts_device FROM live_prediction p JOIN sensor_reading r USING (reading_id) "
        "WHERE r.device_id = %s AND r.ts_device >= %s", (device_id, since))}
    windows = {}
    for r in rows:
        windows.setdefault(fx.window_start(r["ts_device"]), []).append(r)
    written = 0
    for start, readings in sorted(windows.items()):
        values = None if start in done else fx.window_median(readings, bundle["features"])
        if values is None:
            continue
        cls, proba, why = predict_window(values, bundle)
        shap_json = None if cls is None else Jsonb(explain_window(values, cls, bundle))
        written += con.execute(
            "INSERT INTO live_prediction (reading_id, run_id, pred_class, pred_proba, ood_flag, shap_json) "
            "VALUES (%s, %s, %s, %s, %s, %s) ON CONFLICT (reading_id) DO NOTHING",
            (readings[-1]["reading_id"], run_id, cls, proba, bool(why), shap_json)).rowcount
    return written


def record_changes(con, device_id, run_id, since):
    """Derived from stored predictions, so a restarted worker gives the same answer."""
    rows = con.execute(
        "SELECT r.ts_device, r.fw_version, p.pred_class FROM live_prediction p "
        "JOIN sensor_reading r USING (reading_id) WHERE r.device_id = %s AND p.run_id = %s "
        "ORDER BY r.ts_device", (device_id, run_id)).fetchall()
    by_window = {fx.window_start(r["ts_device"]): r for r in rows}
    in_maintenance = maintenance_check(con, device_id)
    changes = fx.confirmed_changes([(w, r["pred_class"]) for w, r in by_window.items()])
    added = 0
    for first, last, old, new in changes:
        start, end = by_window[first]["ts_device"], by_window[last]["ts_device"]
        if end < since or con.execute(
                "SELECT 1 FROM sensor_event WHERE device_id = %s AND kind = 'screening_change' "
                "AND details->>'run_id' = %s AND ts_start <= %s AND ts_end >= %s",
                (device_id, str(run_id), end, start)).fetchone():
            continue
        details = {"from": old, "to": new, "run_id": run_id, "suppressed": in_maintenance(end),
                   "direction": "worse" if SEVERITY[new] > SEVERITY[old] else "better",
                   "synthetic": (by_window[last]["fw_version"] or "").startswith(config.SIM_FW_PREFIX)}
        con.execute(
            "INSERT INTO sensor_event (device_id, ts_start, ts_end, kind, method, details) "
            "VALUES (%s, %s, %s, 'screening_change', 'screening_model', %s)",
            (device_id, start, end, Jsonb(details)))
        added += 1
    return added


def run_once(url, run_id, bundle, now=None, lookback=timedelta(hours=48)):
    with psycopg.connect(url, row_factory=dict_row) as con:
        if not con.execute("SELECT pg_try_advisory_xact_lock(hashtext('aqua.inference')) AS ok"
                           ).fetchone()["ok"]:
            return None
        now = now or con.execute("SELECT now() AS t").fetchone()["t"]
        total = {"predictions": 0, "changes": 0}
        for row in con.execute("SELECT device_id FROM device").fetchall():
            total["predictions"] += predict_device(con, row["device_id"], run_id, bundle, now, lookback)
            total["changes"] += record_changes(con, row["device_id"], run_id, now - lookback)
    return total


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--once", action="store_true")
    ap.add_argument("--run-id", type=int)
    ap.add_argument("--lookback-hours", type=float, default=48)
    ap.add_argument("--allow-no-skill", action="store_true")
    args = ap.parse_args(argv)
    from dotenv import find_dotenv, load_dotenv
    load_dotenv(find_dotenv(usecwd=True))
    try:
        url = config.database_url()
        with psycopg.connect(url, row_factory=dict_row) as con:
            run_id, bundle = load_model(con, args.run_id, args.allow_no_skill)
        print(f"model_run {run_id}: features {bundle['features']}, target {bundle['target']}", flush=True)
        while True:
            started = time.monotonic()
            try:
                result = run_once(url, run_id, bundle, lookback=timedelta(hours=args.lookback_hours))
                print(result or "skipped: another inference worker is running", flush=True)
            except psycopg.OperationalError as e:
                if args.once:
                    raise
                print(f"database unavailable: {e}", flush=True)
            if args.once:
                return 0
            time.sleep(max(0.0, 60 - (time.monotonic() - started)))
    except KeyboardInterrupt:
        return 0
    except (RuntimeError, OSError, psycopg.Error) as e:
        print(f"ERROR: {e}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
