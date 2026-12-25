"""Train E2-live (report 9.1) on the node's features, judge it against the majority class, register it.

Owner: Member 2 (ML). Needs data loaded, `python -m ml.wqi_pipeline write` run, and DATABASE_URL.

  python -m ml.train_live --dry-run          # scores and verdict only, writes nothing
  python -m ml.train_live                    # also data/models/*.joblib + one model_run row

"Beats the majority baseline" (rule fixed before seeing results): in EVERY station-held-out fold,
macro-F1 is higher than the majority model's AND balanced accuracy is higher than the majority
model's (1 / number of classes). The second test matters: guessing at random in the class
proportions can already beat the majority model on macro-F1.
"""
import argparse
import json
import os
import sys
from pathlib import Path

import joblib
import numpy as np
import sklearn

from aqua import features as fx
from aqua.wqi import DEFAULT_METHOD
from ml import experiments as ex

EXPERIMENT = "E2_live"
BUNDLE_FORMAT = 1
MODEL_DIR = Path("data/models")


def evaluate(df, y, folds, feats, model, labels) -> dict:
    fold_rows, truth, preds = [], [], []
    for k, (tr, te) in enumerate(folds):
        ex.check_no_overlap(df, tr, te, k)
        if len(set(y[tr])) < 2:
            continue                                    # a skipped fold blocks the "beats" verdict
        pipe = ex.build_pipeline(feats, [], model).fit(df.iloc[tr][feats], y[tr])
        p = pipe.predict(df.iloc[te][feats])
        m = ex.metrics(y[te], p, labels)
        recalls = [v["recall"] for v in m["per_class"].values() if v["support"]]
        fold_rows.append({"fold": k, "macro_f1": m["macro_f1"],
                          "balanced_accuracy": float(np.mean(recalls)), "n_test": m["n"]})
        truth += list(y[te])
        preds += list(p)
    mean = lambda key: float(np.mean([f[key] for f in fold_rows])) if fold_rows else None
    return {"folds": fold_rows, "macro_f1_mean": mean("macro_f1"),
            "macro_f1_sd": float(np.std([f["macro_f1"] for f in fold_rows], ddof=1))
            if len(fold_rows) > 1 else None,
            "balanced_accuracy_mean": mean("balanced_accuracy"),
            "pooled": ex.metrics(truth, preds, labels) if truth else None}


def beats(model: dict, majority: dict, n_splits: int) -> bool:
    if len(model["folds"]) != n_splits or len(majority["folds"]) != n_splits:
        return False
    return all(a["macro_f1"] > b["macro_f1"] and a["balanced_accuracy"] > b["balanced_accuracy"]
               for a, b in zip(model["folds"], majority["folds"]))


def train(cpcb, target="binary", n_splits=ex.N_SPLITS):
    """(bundle to save, summary for model_run). cpcb = labelled CPCB event rows from ex.assemble."""
    feats, fill = fx.choose_features(cpcb)
    df = cpcb[cpcb[feats].notna().all(axis=1)].reset_index(drop=True)     # complete cases, no imputing
    column, order = ex.TARGETS[target]
    y = df[column].to_numpy(dtype=object)
    labels = [l for l in order if l in set(y)]
    if len(labels) < 2:
        raise ValueError(f"only one class in the training rows: {labels}")
    folds = ex.make_folds(df, y, "group", n_splits)
    models = ex.make_models()
    results = {name: evaluate(df, y, folds, feats, m, labels) for name, m in models.items()}
    real = [n for n in results if n != "majority" and results[n]["folds"]]
    winners = [n for n in real if beats(results[n], results["majority"], n_splits)]
    chosen = max(winners or real, key=lambda n: results[n]["macro_f1_mean"])

    pipe = ex.build_pipeline(feats, [], models[chosen]).fit(df[feats], y)
    ranges, iso = fx.fit_guards(df[feats])
    bundle = {"format": BUNDLE_FORMAT, "pipeline": pipe, "features": feats, "ranges": ranges,
              "iso": iso, "target": target, "sklearn": sklearn.__version__,
              "background": df[feats].sample(min(len(df), 500), random_state=ex.SEED)}  # for SHAP
    summary = {"bundle_format": BUNDLE_FORMAT, "target": target, "chosen_model": chosen,
               "beats_majority": bool(winners), "models": results, "labels": labels,
               "n_rows": len(df), "n_rows_dropped_incomplete": len(cpcb) - len(df),
               "n_stations": int(df["station_id"].nunique()),
               "class_counts": {l: int((y == l).sum()) for l in labels},
               "share_filled": fill, "features": feats, "ranges": ranges,
               "rows_kept_per_year": {str(k): int(v) for k, v in df["year"].value_counts().sort_index().items()},
               "n_splits": n_splits, "seed": ex.SEED, "sklearn": sklearn.__version__}
    return bundle, summary


def report(s: dict) -> str:
    out = [f"E2-live  target={s['target']}  rows={s['n_rows']} at {s['n_stations']} stations "
           f"({s['n_rows_dropped_incomplete']} incomplete rows left out)",
           "share filled: " + ", ".join(f"{c} {v:.0%}" for c, v in s["share_filled"].items()),
           f"features used: {s['features']}", f"rows kept per year: {s['rows_kept_per_year']}",
           f"class counts: {s['class_counts']}"]
    out += [f"  NOT USED: {c} (filled {v:.0%}, needs {fx.MIN_FILL:.0%})"
            for c, v in s["share_filled"].items() if c not in s["features"]]
    for name, r in s["models"].items():
        if not r["folds"]:
            out.append(f"  {name:9s} no fold could be scored")
            continue
        sd = "n/a" if r["macro_f1_sd"] is None else f"{r['macro_f1_sd']:.3f}"
        out.append(f"  {name:9s} macro-F1 {r['macro_f1_mean']:.3f} +/- {sd}   balanced acc "
                   f"{r['balanced_accuracy_mean']:.3f}   macro-F1 per fold "
                   f"{[round(f['macro_f1'], 3) for f in r['folds']]}")
    pooled = s["models"][s["chosen_model"]]["pooled"]
    out.append(f"chosen: {s['chosen_model']}")
    out += [f"  {l}: precision {v['precision']:.2f}  recall {v['recall']:.2f}  n={v['support']}"
            for l, v in pooled["per_class"].items()]
    out.append(f"  confusion (rows true, cols predicted) {pooled['confusion']['labels']}: "
               f"{pooled['confusion']['matrix']}")
    if s["beats_majority"]:
        out.append("VERDICT: E2-live BEATS the majority baseline in every fold. (The model was picked "
                   "on these same folds, so its score is a little optimistic.)")
    else:
        out.append("VERDICT: E2-live does NOT beat the majority baseline. Do not claim the node can "
                   "screen water-quality class; present it as monitoring and anomaly detection.")
    return "\n".join(out)


def register(con, bundle, summary, model_dir=MODEL_DIR) -> int:
    """One model_run row + one joblib file, inside the caller's transaction."""
    run_id = con.execute(
        "INSERT INTO model_run (experiment, feature_set, split_scheme, metrics_json) "
        "VALUES (%s, %s, %s, %s::jsonb) RETURNING run_id",
        (EXPERIMENT, ",".join(bundle["features"]),
         f"GroupKFold(k={summary['n_splits']}) by station group",
         json.dumps(ex._clean(summary)))).fetchone()[0]
    model_dir.mkdir(parents=True, exist_ok=True)
    path = model_dir / f"e2_live_run{run_id}.joblib"
    joblib.dump(bundle, path)
    con.execute("UPDATE model_run SET model_path = %s WHERE run_id = %s", (path.as_posix(), run_id))
    return run_id


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--target", choices=list(ex.TARGETS), default="binary")
    ap.add_argument("--method-version", default=DEFAULT_METHOD.version)
    ap.add_argument("--n-splits", type=int, default=ex.N_SPLITS)
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args(argv)
    from dotenv import find_dotenv, load_dotenv
    load_dotenv(find_dotenv(usecwd=True))
    if not os.environ.get("DATABASE_URL"):
        print("DATABASE_URL is not set", file=sys.stderr)
        return 1
    import psycopg
    with psycopg.connect(os.environ["DATABASE_URL"]) as con:
        samples, stations, context = ex.load_tables(con, args.method_version)
        if samples.empty:
            print("No wqi_result rows. Run: python -m ml.wqi_pipeline write", file=sys.stderr)
            return 1
        cpcb = ex.split_sources(ex.assemble(samples, stations, context))[0]
        bundle, summary = train(cpcb, args.target, args.n_splits)
        summary["method_version"] = args.method_version
        print(report(summary))
        if not args.dry_run:
            print(f"registered model_run run_id={register(con, bundle, summary)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
