"""Turn saved experiment results into CSV tables and PNG plots for the report.

Owner: Member 2 (ML). Run `python -m ml.experiments` first. No numbers are computed or changed
here; this only reshapes what that run saved.

  python -m ml.export_results                 # E0-E4 from data/ml_results/experiments.json
  python -m ml.export_results --live          # + E2-live scores from model_run (needs DATABASE_URL)
"""
import argparse
import json
import os
import sys
from pathlib import Path

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np
import pandas as pd


def tables(results: dict):
    """(scores, per_class, paired) DataFrames."""
    scores, per_class, paired = [], [], []
    for target, t in results["targets"].items():
        for key, e in t["experiments"].items():
            for model, r in e["models"].items():
                scores.append({"target": target, "experiment": key, "split": e["split"], "model": model,
                               "n_rows": e["n_rows"], "n_stations": e["n_stations"],
                               "macro_f1_mean": r["macro_f1_mean"], "macro_f1_sd": r["macro_f1_sd"],
                               "accuracy_mean": r["accuracy_mean"],
                               "features": " ".join(e["features"]["numeric"] + e["features"]["categorical"])})
                for lab, v in (r["pooled"] or {}).get("per_class", {}).items():
                    per_class.append({"target": target, "experiment": key, "model": model, "class": lab, **v})
        for model, p in t.get("paired_E2_vs_E4", {}).items():
            paired.append({"target": target, "model": model, "E4_minus_E2_mean": p["mean_diff"],
                           "sd": p["sd_diff"], "folds_E4_better": p["folds_b_better"],
                           "folds": len(p["folds"]), "wilcoxon_p": p["wilcoxon_p_two_sided"],
                           "smallest_possible_p": p["smallest_possible_p"]})
    return pd.DataFrame(scores), pd.DataFrame(per_class), pd.DataFrame(paired)


def plot_scores(scores: pd.DataFrame, target: str, path):
    s = scores[scores["target"] == target]
    exps = [f"{k}\n(random split)" if sp == "random" else k
            for k, sp in s[["experiment", "split"]].drop_duplicates().itertuples(index=False)]
    keys, models = list(s["experiment"].unique()), list(s["model"].unique())
    fig, ax = plt.subplots(figsize=(1.6 + 1.4 * len(keys), 4.5))
    width = 0.8 / len(models)
    for i, (model, colour, hatch) in enumerate(zip(models, ["#999999", "#4C72B0", "#DD8452", "#55A868"],
                                                   ["", "//", "..", "xx"])):
        m = s[s["model"] == model].set_index("experiment").reindex(keys)
        ax.bar(np.arange(len(keys)) + i * width, m["macro_f1_mean"].astype(float), width, label=model,
               yerr=m["macro_f1_sd"].astype(float).fillna(0), capsize=2, color=colour, hatch=hatch,
               edgecolor="white")
    ax.set_xticks(np.arange(len(keys)) + width * (len(models) - 1) / 2, exps)
    ax.set_ylim(0, 1)
    ax.set_ylabel("macro-F1 (mean over folds, bar = sd)")
    ax.set_title(f"Macro-F1 by experiment, target: {target}")
    ax.legend(ncol=len(models), fontsize=8)
    fig.tight_layout()
    fig.savefig(path, dpi=150)
    plt.close(fig)


def plot_confusion(confusion: dict, title: str, path):
    labels, m = confusion["labels"], np.array(confusion["matrix"])
    fig, ax = plt.subplots(figsize=(2.5 + len(labels), 2 + len(labels)))
    ax.imshow(m, cmap="Blues")
    for (i, j), v in np.ndenumerate(m):
        ax.text(j, i, str(v), ha="center", va="center", color="white" if v > m.max() / 2 else "black")
    ax.set_xticks(range(len(labels)), labels, rotation=30, ha="right")
    ax.set_yticks(range(len(labels)), labels)
    ax.set_xlabel("predicted")
    ax.set_ylabel("true")
    ax.set_title(title, fontsize=10)
    fig.tight_layout()
    fig.savefig(path, dpi=150)
    plt.close(fig)


def export(results: dict, out: Path):
    out.mkdir(parents=True, exist_ok=True)
    scores, per_class, paired = tables(results)
    for name, table in (("scores", scores), ("per_class", per_class), ("paired_E2_vs_E4", paired)):
        if len(table):
            table.to_csv(out / f"{name}.csv", index=False)
    for target, t in results["targets"].items():
        plot_scores(scores, target, out / f"macro_f1_{target}.png")
        for key, e in t["experiments"].items():
            real = {n: r for n, r in e["models"].items() if n != "majority" and r["pooled"]}
            if real:
                best = max(real, key=lambda n: real[n]["macro_f1_mean"])
                plot_confusion(real[best]["pooled"]["confusion"], f"{key} {best}, held-out rows, {target}",
                               out / f"confusion_{target}_{key}.png")


def export_live(con, out: Path) -> int:
    """Scores of the newest E2-live model (the one the inference worker serves). Returns run_id."""
    row = con.execute("SELECT run_id, metrics_json FROM model_run WHERE experiment = 'E2_live' "
                      "AND metrics_json ? 'bundle_format' ORDER BY run_id DESC LIMIT 1").fetchone()
    if row is None:
        raise RuntimeError("no E2-live model in model_run. Run: python -m ml.train_live")
    run_id, m = row
    out.mkdir(parents=True, exist_ok=True)
    pd.DataFrame([{"run_id": run_id, "target": m["target"], "model": name, "chosen": name == m["chosen_model"],
                   "beats_majority_overall_verdict": m["beats_majority"], "n_rows": m["n_rows"],
                   "n_stations": m["n_stations"], "macro_f1_mean": r["macro_f1_mean"],
                   "macro_f1_sd": r["macro_f1_sd"], "balanced_accuracy_mean": r["balanced_accuracy_mean"],
                   "features": " ".join(m["features"])} for name, r in m["models"].items()]
                 ).to_csv(out / "e2_live_scores.csv", index=False)
    plot_confusion(m["models"][m["chosen_model"]]["pooled"]["confusion"],
                   f"E2-live {m['chosen_model']}, held-out rows, run {run_id}", out / "confusion_e2_live.png")
    return run_id


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--results", default="data/ml_results/experiments.json")
    ap.add_argument("--out", default="data/ml_results/export")
    ap.add_argument("--live", action="store_true")
    args = ap.parse_args(argv)
    path, out = Path(args.results), Path(args.out)
    if not path.exists():
        print(f"{path} not found. Run: python -m ml.experiments", file=sys.stderr)
        return 1
    export(json.loads(path.read_text(encoding="utf-8")), out)
    if args.live:
        from dotenv import find_dotenv, load_dotenv
        load_dotenv(find_dotenv(usecwd=True))
        import psycopg
        with psycopg.connect(os.environ["DATABASE_URL"]) as con:
            print(f"E2-live run_id={export_live(con, out)}")
    print(f"wrote {len(list(out.iterdir()))} files to {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
