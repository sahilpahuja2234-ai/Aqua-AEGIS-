# ml

Training and evaluation code. Owner: Member 2 (ML).

## SHAP and result export

SHAP describes what the model's output is **associated** with. It never shows a cause.
Run after `ml.wqi_pipeline write`, `ml.experiments` and (for the node) `ml.train_live`:

```bash
python -m pytest tests/test_explain.py -v
python -m ml.explain --log-db                        # E2: station_prediction + plots
python -m ml.explain --experiment E4 --log-db        # needs rainfall and station_context
python -m ml.explain --experiment E2_live --log-db   # global SHAP of the node's model
python -m ml.export_results --live                   # experiment tables and plots
python -m workers.inference --once                   # fills live_prediction.shap_json
```

Output goes to `data/ml_results/` (not committed).

### Interface for the dashboard (Member 4)

```sql
-- newest station-level SHAP run (global importance is in metrics_json->'global')
SELECT run_id, metrics_json FROM model_run
WHERE experiment = 'E2' AND metrics_json->>'kind' = 'station_shap'
  AND metrics_json->>'target' = 'binary'
ORDER BY run_id DESC LIMIT 1;
-- one sample
SELECT pred_class, pred_proba, shap_json FROM station_prediction WHERE sample_id = %s AND run_id = %s;
-- live: shap_json is NULL when ood_flag is true
SELECT pred_class, pred_proba, ood_flag, shap_json FROM live_prediction WHERE reading_id = %s;
```

`shap_json`: `label`, `note`, `explainer`, `space`, `explained_class`, `base_value`, `output_value`,
`features[]` of `{name, value, shap, imputed}`.
- Label the bars **Association**, and show `space` as the unit (probability or log-odds).
- Positive `shap` means towards `explained_class`, which is not always `pred_class`.
- To find the served live model, filter `metrics_json ? 'bundle_format'`, not only `experiment = 'E2_live'`.
