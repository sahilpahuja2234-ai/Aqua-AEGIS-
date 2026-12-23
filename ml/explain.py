"""SHAP for the winning model (report 9.7). SHAP shows ASSOCIATION with the model output, never cause.

Owner: Member 2 (ML). Needs data loaded, `python -m ml.wqi_pipeline write` run, and DATABASE_URL.

  python -m ml.explain                                   # E2, binary: files only
  python -m ml.explain --log-db                          # + one model_run row + station_prediction
  python -m ml.explain --experiment E4 --target five_band
  python -m ml.explain --experiment E2_live --log-db     # global SHAP of the node's model

Every station-level value is OUT OF FOLD: the sample's station was not in the model that predicted
and explained it. "Winning model" = highest mean macro-F1 over those folds (majority excluded).
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import warnings
from pathlib import Path

import matplotlib
matplotlib.use("Agg")                        # write files, never open a window
import matplotlib.pyplot as plt
import numpy as np
import pandas as pd
import shap
import sklearn
from sklearn.ensemble import HistGradientBoostingClassifier, RandomForestClassifier
from sklearn.linear_model import LogisticRegression

from aqua.wqi import DEFAULT_METHOD
from ml import experiments as ex

NOTE = "Association between an input and the model output. Not a cause."
CHOICES = ("E1", "E2", "E3", "E4", "E2_live")          # station-held-out experiments only


class Explainer:
    """SHAP for a fitted `ex.build_pipeline` pipeline, reported per ORIGINAL column.

    Calling it on raw rows returns (values[row, column, class], base[class]).
    base + sum(values) = the model output, in the units named by .space.
    """

    def __init__(self, pipe, background=None):
        self.prep, model = pipe.named_steps["prep"], pipe.named_steps["model"]
        self.classes = [str(c) for c in pipe.classes_]
        self.features = list(self.prep.feature_names_in_)
        cats = [c for name, _, cols in self.prep.transformers_ if name == "cat" for c in cols]
        self.owner = []                      # transformed column -> original column
        for out_name in self.prep.get_feature_names_out():
            part, col = out_name.split("__", 1)
            if part == "cat":                # one-hot "basin_Narmada" belongs to "basin"
                col = max((c for c in cats if col.startswith(c + "_")), key=len)
            self.owner.append(self.features.index(col))

        if isinstance(model, (RandomForestClassifier, HistGradientBoostingClassifier)):
            self.name, self._shap = "TreeExplainer", shap.TreeExplainer(model)
        elif isinstance(model, LogisticRegression):
            if background is None:
                raise RuntimeError("logistic regression needs background rows. Retrain: python -m ml.train_live")
            bg = self.prep.transform(background[self.features])
            self.name = "LinearExplainer"
            self._shap = shap.LinearExplainer(model, shap.maskers.Independent(bg, max_samples=len(bg)))
        else:
            raise TypeError(f"no SHAP explainer set up for {type(model).__name__}")
        if isinstance(model, RandomForestClassifier):
            self.space = "probability"
        else:
            self.space = "log-odds" if len(self.classes) == 2 else "raw score (before softmax)"

    def __call__(self, X):
        values = np.asarray(self._shap.shap_values(self.prep.transform(X[self.features])), dtype=float)
        base = np.atleast_1d(self._shap.expected_value).astype(float)
        if values.ndim == 2:                 # binary boosting/logistic: one output, for classes_[1]
            values, base = np.stack([-values, values], axis=2), np.array([-base[0], base[0]])
        out = np.zeros((len(X), len(self.features), len(self.classes)))
        for j, column in enumerate(self.owner):
            out[:, column, :] += values[:, j, :]
        return out, base


def explained_class(pred: str, classes) -> str:
    """Binary: always explain Poor-or-worse, so a positive value always means "towards poor".
    Five bands: explain the predicted band."""
    return ex.POOR_OR_WORSE if ex.POOR_OR_WORSE in classes else pred


def shap_record(explainer: Explainer, values, base, row, pred: str) -> dict:
    """The shap_json of one prediction. values = [column, class], row = the raw input values."""
    cls = explained_class(pred, explainer.classes)
    k = explainer.classes.index(cls)
    features = [{"name": name, "value": None if pd.isna(row[name]) else row[name],
                 "shap": values[i, k], "imputed": bool(pd.isna(row[name]))}
                for i, name in enumerate(explainer.features)]
    return ex._clean({"label": "Association", "note": NOTE, "explainer": explainer.name,
                      "space": explainer.space, "explained_class": cls, "base_value": base[k],
                      "output_value": base[k] + values[:, k].sum(), "features": features})


def out_of_fold(df, y, folds, num, cat, model, rows, labels) -> dict:
    """Fit on the training stations of each fold, predict and explain the held-out ones."""
    X = df[num + cat]
    n, f, k_all = len(df), len(num + cat), len(labels)
    res = {"values": np.zeros((n, f, k_all)), "pred": np.full(n, None, dtype=object),
           "proba": np.full(n, np.nan), "fold": np.full(n, -1), "records": [None] * n}
    for fold, (tr, te) in enumerate(folds):
        tr, te = tr[rows[tr]], te[rows[te]]
        ex.check_no_overlap(df, tr, te, fold)
        if len(te) == 0 or len(set(y[tr])) < 2:
            continue                                    # same skip rule as ex.cross_validate
        with warnings.catch_warnings():
            warnings.filterwarnings("ignore", message="Skipping features without any observed values")
            pipe = ex.build_pipeline(num, cat, model).fit(X.iloc[tr], y[tr])
            explainer = Explainer(pipe, X.iloc[tr])
            proba = pipe.predict_proba(X.iloc[te])
            values, base = explainer(X.iloc[te])
        cols = [labels.index(c) for c in explainer.classes]
        res["values"][np.ix_(te, range(f), cols)] = values
        for j, i in enumerate(te):
            best = proba[j].argmax()
            res["pred"][i], res["proba"][i] = explainer.classes[best], proba[j, best]
            res["fold"][i] = fold
            res["records"][i] = shap_record(explainer, values[j], base, X.iloc[i], res["pred"][i])
        res["explainer"], res["space"] = explainer.name, explainer.space
    return res


def global_importance(res, df, features, labels) -> pd.DataFrame:
    """Mean |SHAP| per column over held-out rows, with the spread between folds."""
    done = res["fold"] >= 0
    binary = ex.POOR_OR_WORSE in labels
    cls = [labels.index(ex.POOR_OR_WORSE)] if binary else list(range(len(labels)))
    a = np.abs(res["values"][done])
    per_row, fold = a[:, :, cls].mean(axis=2), res["fold"][done]
    per_fold = np.array([per_row[fold == k].mean(axis=0) for k in np.unique(fold)])
    table = pd.DataFrame({
        "feature": features, "mean_abs_shap": per_row.mean(axis=0),
        "fold_sd": per_fold.std(axis=0, ddof=1) if len(per_fold) > 1 else np.nan,
        "share_missing": df.loc[done, features].isna().mean().to_numpy(),
        "also_used_in_wqi_label": [c in ex.WQI_CHEMISTRY for c in features]})
    if not binary:
        for k, lab in enumerate(labels):
            table[f"mean_abs_shap[{lab}]"] = a[:, :, k].mean(axis=0)
    return table.sort_values("mean_abs_shap", ascending=False).reset_index(drop=True)


def plot_global(table, title, unit, path):
    t = table.iloc[::-1]
    names = [f + (" *" if used else "") for f, used in zip(t["feature"], t["also_used_in_wqi_label"])]
    fig, ax = plt.subplots(figsize=(8, 1.8 + 0.4 * len(t)))
    ax.barh(names, t["mean_abs_shap"], xerr=t["fold_sd"].fillna(0), color="#4C72B0", capsize=3)
    ax.set_xlabel(f"mean |SHAP| ({unit}); bar line = sd between folds")
    ax.set_title(title, fontsize=11)
    fig.text(0.01, 0.01, f"{NOTE}   * column is also part of the WQI label.", fontsize=8)
    fig.tight_layout(rect=(0, 0.05, 1, 1))
    fig.savefig(path, dpi=150)
    plt.close(fig)


def plot_beeswarm(values, X, title, path):
    """One dot per held-out sample. Colour = input value (grey: missing or a category)."""
    shown = X.apply(lambda c: c if pd.api.types.is_numeric_dtype(c) else pd.Series(np.nan, index=c.index))
    with warnings.catch_warnings():
        warnings.filterwarnings("ignore", message="All-NaN slice")       # a category has no colour
        shap.summary_plot(values, shown.astype(float), show=False, plot_size=(8, 1.8 + 0.45 * X.shape[1]),
                          rng=np.random.default_rng(ex.SEED))            # dot jitter
    plt.title(f"{title}\n{NOTE}", fontsize=10)
    plt.xlabel("SHAP value (association with the model output)")
    plt.tight_layout()
    plt.savefig(path, dpi=150)
    plt.close("all")


def prepare(cpcb, experiment: str, target: str, n_splits: int, model_name=None):
    """Rows, columns, folds and the winning model, chosen the same way the experiment was scored."""
    models = ex.make_models()
    column, order = ex.TARGETS[target]
    if experiment == "E2_live":              # exactly the features and model train_live would pick
        from ml import train_live
        _, s = train_live.train(cpcb, target, n_splits)
        df = cpcb[cpcb[s["features"]].notna().all(axis=1)].reset_index(drop=True)
        rows, num, cat = np.ones(len(df), dtype=bool), s["features"], []
        y = df[column].to_numpy(dtype=object)
        folds = ex.make_folds(df, y, "group", n_splits)
        scores = {m: r["macro_f1_mean"] for m, r in s["models"].items()}
        winner = s["chosen_model"]
    else:
        df, spec = cpcb, ex.EXPERIMENTS[experiment]
        rows = ex.context_complete(df) if spec.context else np.ones(len(df), dtype=bool)
        y = df[column].to_numpy(dtype=object)
        folds = ex.make_folds(df, y, "group", n_splits)
        result = ex.run_experiment(df, y, folds, spec, rows, [l for l in order if l in set(y)], models)
        num, cat = result["features"]["numeric"], result["features"]["categorical"]
        scores = {m: r["macro_f1_mean"] for m, r in result["models"].items()}
        winner = max((m for m in scores if m != "majority" and scores[m] is not None), key=scores.get)
    labels = [l for l in order if l in set(y[rows])]
    name = model_name or winner
    return {"df": df, "y": y, "folds": folds, "num": num, "cat": cat, "rows": rows,
            "labels": labels, "model_name": name, "model": models[name], "scores": scores}


def explain(cpcb, experiment="E2", target="binary", n_splits=ex.N_SPLITS, model_name=None, out=None):
    """(summary, station_prediction rows). Writes tables and plots if `out` is given."""
    p = prepare(cpcb, experiment, target, n_splits, model_name)
    df, features, labels = p["df"], p["num"] + p["cat"], p["labels"]
    res = out_of_fold(df, p["y"], p["folds"], p["num"], p["cat"], p["model"], p["rows"], labels)
    done = np.flatnonzero(res["fold"] >= 0)
    table = global_importance(res, df, features, labels)
    preds = [(int(df["sample_id"].iat[i]), str(res["pred"][i]), float(res["proba"][i]), res["records"][i])
             for i in done]
    summary = ex._clean({
        "kind": "station_shap", "label": "Association", "note": NOTE, "experiment": experiment,
        "target": target, "model": p["model_name"], "explainer": res["explainer"], "space": res["space"],
        "features": features, "labels": labels, "macro_f1_mean": p["scores"][p["model_name"]],
        "majority_macro_f1_mean": p["scores"]["majority"], "n_rows": len(done), "n_splits": n_splits,
        "seed": ex.SEED, "shap": shap.__version__, "sklearn": sklearn.__version__,
        "global": table.to_dict(orient="records")})

    if out is not None:
        folder = Path(out) / f"{experiment}_{target}_{p['model_name']}"
        folder.mkdir(parents=True, exist_ok=True)
        unit = res["space"]
        title = f"{experiment}, {target}, {p['model_name']}: held-out stations"
        table.to_csv(folder / "global_importance.csv", index=False)
        plot_global(table, title, unit, folder / "global_importance.png")
        long = [{"sample_id": int(df["sample_id"].iat[i]), "station_id": df["station_id"].iat[i],
                 "fold": int(res["fold"][i]), "pred_class": res["pred"][i], "pred_proba": res["proba"][i],
                 "explained_class": rec["explained_class"], "space": rec["space"],
                 "base_value": rec["base_value"], "feature": f["name"], "value": f["value"],
                 "shap": f["shap"], "imputed": f["imputed"]}
                for i, rec in ((i, res["records"][i]) for i in done) for f in rec["features"]]
        pd.DataFrame(long).to_csv(folder / "sample_shap.csv", index=False)
        for lab in ([ex.POOR_OR_WORSE] if ex.POOR_OR_WORSE in labels else labels):
            safe = lab.replace(" ", "_")
            plot_beeswarm(res["values"][done][:, :, labels.index(lab)], df[features].iloc[done],
                          f"{title}; towards '{lab}' ({unit})", folder / f"beeswarm_{safe}.png")
        (folder / "summary.json").write_text(json.dumps(summary, indent=1), encoding="utf-8")
    return summary, preds


def store(con, summary, preds) -> int:
    """One model_run row + its station_prediction rows, inside the caller's transaction."""
    run_id = con.execute(
        "INSERT INTO model_run (experiment, feature_set, split_scheme, metrics_json) "
        "VALUES (%s, %s, %s, %s::jsonb) RETURNING run_id",
        (summary["experiment"], ",".join(summary["features"]),
         f"GroupKFold(k={summary['n_splits']}) by station group; out-of-fold SHAP",
         json.dumps(summary))).fetchone()[0]
    with con.cursor() as cur:
        cur.executemany(
            "INSERT INTO station_prediction (sample_id, run_id, pred_class, pred_proba, shap_json) "
            "VALUES (%s, %s, %s, %s, %s::jsonb)",
            [(sid, run_id, cls, proba, json.dumps(rec)) for sid, cls, proba, rec in preds])
    return run_id


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--experiment", choices=CHOICES, default="E2")
    ap.add_argument("--target", choices=list(ex.TARGETS), default="binary")
    ap.add_argument("--model", choices=["logreg", "rf", "gb"], help="override the winning model")
    ap.add_argument("--method-version", default=DEFAULT_METHOD.version)
    ap.add_argument("--n-splits", type=int, default=ex.N_SPLITS)
    ap.add_argument("--out", default="data/ml_results/shap")
    ap.add_argument("--log-db", action="store_true", help="write model_run + station_prediction")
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
        summary, preds = explain(cpcb, args.experiment, args.target, args.n_splits, args.model, args.out)
        summary["method_version"] = args.method_version
        print(f"{args.experiment} {args.target}: {summary['model']} with {summary['explainer']} "
              f"({summary['space']}), {len(preds)} held-out rows")
        print(f"macro-F1 {summary['macro_f1_mean']:.3f} vs majority {summary['majority_macro_f1_mean']:.3f}")
        if summary["macro_f1_mean"] <= summary["majority_macro_f1_mean"]:
            print("WARNING: this model is no better than the majority class. Its SHAP values say "
                  "nothing useful about water.")
        if args.experiment == "E1":
            print("WARNING: E1 inputs build the WQI label, so SHAP mostly re-finds the formula.")
        print(pd.DataFrame(summary["global"]).iloc[:, :5].to_string(index=False))
        print(NOTE)
        if args.log_db:
            print(f"wrote model_run run_id={store(con, summary, preds)} and {len(preds)} station_prediction rows")
    return 0


if __name__ == "__main__":
    sys.exit(main())
