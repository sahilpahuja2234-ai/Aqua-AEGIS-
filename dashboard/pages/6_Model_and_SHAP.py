"""Page 6: Model and SHAP — Predictions, model runs, split scheme, and SHAP."""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pandas as pd
import streamlit as st

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from dashboard.common import (
    ASSOCIATION,
    PREDICTED,
    fetch_model_runs,
    fetch_station_predictions,
    label_tag,
    render_labeled_metric,
)

st.set_page_config(page_title="Model & SHAP · Aqua Aegis", layout="wide")
st.title("Model and SHAP")
st.caption("Why was a station or sample flagged, and how did the model perform?")

try:
    runs_df = fetch_model_runs()
except Exception as exc:
    st.error(f"Could not connect to PostgreSQL: {exc}")
    st.stop()

if runs_df.empty:
    st.info("No model runs found in `model_run`. Run `ml/experiments.py` to log experiments.")
    st.stop()

runs_df["label"] = (
    "Run " + runs_df["run_id"].astype(str)
    + " · " + runs_df["experiment"].astype(str)
    + " (" + runs_df["feature_set"].astype(str)
    + " / " + runs_df["split_scheme"].astype(str) + ")"
)
selected_run_label = st.selectbox("Select model run", runs_df["label"].tolist())
run_row = runs_df[runs_df["label"] == selected_run_label].iloc[0]
run_id = int(run_row["run_id"])

# Model run metadata & metrics
metrics = run_row["metrics_json"]
if isinstance(metrics, str):
    metrics = json.loads(metrics)

c1, c2, c3, c4 = st.columns(4)
render_labeled_metric(c1, "Experiment", str(run_row["experiment"]), PREDICTED)
render_labeled_metric(c2, "Feature set", str(run_row["feature_set"]), PREDICTED)
render_labeled_metric(c3, "Split scheme", str(run_row["split_scheme"]), PREDICTED)
macro_f1 = metrics.get("macro_f1") if isinstance(metrics, dict) else None
render_labeled_metric(c4, "Macro-F1", f"{macro_f1:.3f}" if macro_f1 is not None else "—", PREDICTED)

if isinstance(metrics, dict):
    with st.expander("Full metrics JSON"):
        st.json(metrics)

# Predictions & SHAP
preds_df = fetch_station_predictions(run_id)
st.subheader(f"Station predictions {label_tag(PREDICTED)}")
if preds_df.empty:
    st.info(f"No predictions stored in `station_prediction` for `run_id = {run_id}`.")
    st.stop()

n_stations = preds_df["station_id"].nunique()
st.caption(f"n = {n_stations} station(s), {len(preds_df)} prediction(s).")
st.dataframe(
    preds_df[["sample_id", "station_id", "station_name", "district", "year", "actual_band", "pred_class", "pred_proba"]],
    use_container_width=True,
    hide_index=True,
)

# Global & Local SHAP
st.subheader(f"SHAP feature contributions {label_tag(ASSOCIATION)}")
st.caption("SHAP values show feature association with the model's output, not causal mechanisms.")

shap_rows = []
for val in preds_df["shap_json"].dropna():
    d = json.loads(val) if isinstance(val, str) else val
    if isinstance(d, dict):
        shap_rows.append(d)

if not shap_rows:
    st.info("No `shap_json` values stored for this run.")
else:
    shap_df = pd.DataFrame(shap_rows)
    mean_abs = shap_df.abs().mean().sort_values(ascending=False)
    st.markdown(f"**Global mean |SHAP|** (n = {n_stations} station(s), {len(shap_df)} sample(s))")
    st.bar_chart(mean_abs)

    sample_ids = preds_df[preds_df["shap_json"].notna()]["sample_id"].tolist()
    if sample_ids:
        sel_sid = st.selectbox("Inspect local SHAP for sample_id", sample_ids)
        sel_row = preds_df[preds_df["sample_id"] == sel_sid].iloc[0]
        local_d = json.loads(sel_row["shap_json"]) if isinstance(sel_row["shap_json"], str) else sel_row["shap_json"]
        if isinstance(local_d, dict):
            local_s = pd.Series(local_d).sort_values()
            st.markdown(f"**Local SHAP for `sample_id = {sel_sid}`** (Predicted: `{sel_row['pred_class']}`)")
            st.bar_chart(local_s)
