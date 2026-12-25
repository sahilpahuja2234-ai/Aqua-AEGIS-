"""SHAP and result export. ALL DATA IS SYNTHETIC: it proves the mechanics only.

  python -m pytest tests/test_explain.py -v        (DATABASE_URL adds the end-to-end test)
"""
import json
from datetime import datetime, timedelta, timezone

import numpy as np
import pytest

from aqua.wqi import DEFAULT_METHOD
from ml import experiments as ex
from ml import explain, export_results, train_live
from test_experiments import fake_tables
from test_live import T0, fake_rows
from workers import inference

COLS = ["do_mg_l", "ec_us_cm"]


@pytest.fixture(autouse=True)
def small_forest(monkeypatch):
    monkeypatch.setattr(ex, "RF_TREES", 15)


def frame_with_basin():
    samples, stations, context = fake_tables()
    stations["basin"] = [["Narmada", "Tapi", "Mahi"][i % 3] for i in range(len(stations))]
    return ex.assemble(samples, stations, context)


@pytest.mark.parametrize("target", ["y_binary", "y_five_band"])
@pytest.mark.parametrize("name", ["logreg", "rf", "gb"])
def test_values_add_up_to_the_model_output(name, target):
    df = frame_with_basin()
    pipe = ex.build_pipeline(COLS, ["basin"], ex.make_models()[name]).fit(df[COLS + ["basin"]], df[target])
    explainer = explain.Explainer(pipe, df)
    X = df[COLS + ["basin"]].iloc[:25]
    values, base = explainer(X)
    assert values.shape == (25, 3, len(pipe.classes_))             # one-hot basin is ONE column again
    total = base + values.sum(axis=1)
    if name == "rf":
        np.testing.assert_allclose(total, pipe.predict_proba(X), atol=1e-6)
    else:
        raw = pipe.decision_function(X)
        np.testing.assert_allclose(total, np.c_[-raw, raw] if raw.ndim == 1 else raw, atol=1e-6)


def test_tds_is_dropped_only_when_ec_is_present():
    df = frame_with_basin()
    df["tds_mg_l"] = df["ec_us_cm"] * 0.5
    rows = np.ones(len(df), dtype=bool)
    both = ex.Experiment("X", "group", ("ph", "ec_us_cm", "tds_mg_l"), False, "test")
    num, _, dropped = ex.resolve_columns(both, df, rows)
    assert num == ["ph", "ec_us_cm"] and dropped == []
    assert "tds_mg_l" in ex.resolve_columns(ex.EXPERIMENTS["E1"], df, rows)[0]   # no EC there: TDS stays


def test_station_shap_is_held_out_and_exported(tmp_path):
    df = frame_with_basin()
    summary, preds = explain.explain(df, "E4", "binary", model_name="rf", out=tmp_path)
    assert len(preds) == len(df) and "basin" in summary["features"]
    for _, cls, proba, rec in preds[:50]:                          # RF: output = P(Poor-or-worse)
        p_poor = proba if cls == ex.POOR_OR_WORSE else 1 - proba
        assert rec["explained_class"] == ex.POOR_OR_WORSE
        assert rec["output_value"] == pytest.approx(p_poor, abs=1e-6)
    folder = tmp_path / "E4_binary_rf"
    for name in ("global_importance.csv", "global_importance.png", "sample_shap.csv",
                 "beeswarm_Poor-or-worse.png", "summary.json"):
        assert (folder / name).stat().st_size > 0


def test_five_bands_explain_the_predicted_band(tmp_path):
    summary, preds = explain.explain(frame_with_basin(), "E2", "five_band", model_name="logreg", out=tmp_path)
    assert all(rec["explained_class"] == cls for _, cls, _, rec in preds)
    assert all(f"mean_abs_shap[{lab}]" in summary["global"][0] for lab in summary["labels"])


def test_the_column_that_carries_the_signal_ranks_first():
    df = fake_rows(True)
    df["do_mg_l"] = np.nan
    spec = ex.Experiment("T", "group", ("ph", "ec_us_cm"), False, "test")
    y = df["y_binary"].to_numpy(dtype=object)
    res = explain.out_of_fold(df, y, ex.make_folds(df, y, "group", 5), list(spec.sample_cols), [],
                              ex.make_models()["rf"], np.ones(len(df), dtype=bool),
                              [ex.ACCEPTABLE, ex.POOR_OR_WORSE])
    table = explain.global_importance(res, df, ["ph", "ec_us_cm"], [ex.ACCEPTABLE, ex.POOR_OR_WORSE])
    assert table["feature"].iat[0] == "ec_us_cm"


def test_export_experiment_tables(tmp_path):
    df = frame_with_basin()
    results, _ = ex.run_all(df, df.iloc[:0], ["binary"], ["E2", "E4"])
    export_results.export(json.loads(json.dumps(ex._clean(results))), tmp_path)
    for name in ("scores.csv", "per_class.csv", "paired_E2_vs_E4.csv", "macro_f1_binary.png",
                 "confusion_binary_E2.png"):
        assert (tmp_path / name).stat().st_size > 0


def test_end_to_end_database(db, monkeypatch, tmp_path):
    data = fake_rows(True)
    data["do_mg_l"] = np.random.default_rng(1).normal(6, 1, len(data))
    for sid in data["station_id"].unique():
        db.execute("INSERT INTO station (station_id, name) VALUES (%s, %s)", (sid, sid))
    for i, r in enumerate(data.itertuples()):
        sample_id = db.execute(
            "INSERT INTO sample (station_id, sample_date, year, stat, ph, ec_us_cm, do_mg_l, source) VALUES "
            "(%s, %s, 2020, 'inst', %s, %s, %s, 'cpcb_event') RETURNING sample_id",
            (r.station_id, datetime(2020, 1, 1) + timedelta(days=i % 30), r.ph, r.ec_us_cm,
             r.do_mg_l)).fetchone()[0]
        db.execute("INSERT INTO wqi_result VALUES (%s, %s, %s, '{ph}', %s)",
                   (sample_id, r.wqi, r.band, DEFAULT_METHOD.version))
    monkeypatch.chdir(tmp_path)

    assert explain.main(["--log-db"]) == 0
    n, classes = db.execute("SELECT count(*), count(DISTINCT pred_class) FROM station_prediction "
                            "WHERE shap_json->>'label' = 'Association'").fetchone()
    assert n == len(data) and classes == 2

    assert train_live.main([]) == 0
    for window, ec in enumerate([400, 800, 5000]):
        for minute in range(15):
            db.execute("INSERT INTO sensor_reading (device_id, ts_device, ph, ec_us_cm_25c, fw_version) "
                       "VALUES ('node-01', %s, 7.5, %s, 'sim-0.1')",
                       (T0 + timedelta(minutes=15 * window + minute), ec))
    assert inference.main(["--once", "--lookback-hours", "100000"]) == 0
    rows = db.execute("SELECT ood_flag, shap_json FROM live_prediction ORDER BY reading_id").fetchall()
    assert [ood for ood, _ in rows] == [False, False, True]
    assert rows[2][1] is None                                      # no class, so nothing to explain
    assert {f["name"] for f in rows[0][1]["features"]} == {"ph", "ec_us_cm"}

    results = tmp_path / "live"
    assert explain.main(["--experiment", "E2_live", "--log-db"]) == 0
    run_id = export_results.export_live(db, results)
    assert (results / "e2_live_scores.csv").exists() and run_id > 0
    # a SHAP-only run must never be picked up as the served model
    assert inference.main(["--once", "--lookback-hours", "100000"]) == 0
