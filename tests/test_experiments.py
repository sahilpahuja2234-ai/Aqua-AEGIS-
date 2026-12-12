"""Tests for ml/experiments.py.

Run:  python -m pytest tests/test_experiments.py -v
      DATABASE_URL=postgresql://... python -m pytest tests/test_experiments.py -v   (adds the DB test)

ALL DATA HERE IS SYNTHETIC. It exists to prove the code's mechanics (folds, leakage check, pairing,
labels), never to say anything about water quality. No score from these tests means anything.
"""
import os
import uuid
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

import ml.experiments as ex
from aqua.wqi import DEFAULT_METHOD, band_for

ROOT = Path(__file__).parents[1]


@pytest.fixture(autouse=True)
def small_forest(monkeypatch):
    monkeypatch.setattr(ex, "RF_TREES", 15)


def fake_tables(n_stations=24, per=30, seed=0, with_context=True, nwmp=False):
    rng = np.random.default_rng(seed)
    ids = [f"S{i:02d}" for i in range(n_stations)]
    stations = pd.DataFrame({"station_id": ids, "lat": 22.0 + 0.2 * np.arange(n_stations),
                             "lon": 75.0 + 0.2 * np.arange(n_stations), "basin": None})
    effect = rng.normal(0, 1, n_stations)
    rows = []
    for i, sid in enumerate(ids):
        for j in range(per):
            do, bod = rng.normal(6, 1.5), abs(rng.normal(3, 1.5)) + effect[i]
            wqi = 35 + 8 * bod + 4 * (7 - do) + 8 * effect[i] + rng.normal(0, 4)
            rows.append({"station_id": sid, "sample_date": None, "year": 2020, "stat": "inst",
                         "source": ex.CPCB_SOURCE, "temp_c": rng.normal(25, 3), "ph": rng.normal(7.5, 0.4),
                         "ec_us_cm": abs(rng.normal(500, 150)), "do_mg_l": do, "bod_mg_l": abs(bod),
                         "nitrate_mg_l": abs(rng.normal(2, 1)), "fecal_coliform": abs(rng.normal(800, 400)),
                         "tds_mg_l": np.nan, "turbidity_ntu": np.nan, "wqi": max(wqi, 1.0),
                         "rain_7d": abs(rng.normal(10, 5)), "rain_30d": abs(rng.normal(60, 20)) + 20,
                         "rain_90d": abs(rng.normal(200, 50)) + 100, "params_used": ["ph", "do", "bod"]})
    samples = pd.DataFrame(rows)
    samples["band"] = samples["wqi"].map(band_for)
    samples.insert(0, "sample_id", np.arange(1, len(samples) + 1))
    if nwmp:
        extra = samples.iloc[:20].copy()
        extra["sample_id"] = np.arange(10_001, 10_021)
        extra["source"] = "nwmp2024_physico"
        extra["stat"] = "min"
        extra["station_id"] = ["S00"] * 10 + ["N01"] * 10       # S00 seen in training, N01 not
        samples = pd.concat([samples, extra], ignore_index=True)
        stations = pd.concat([stations, pd.DataFrame({"station_id": ["N01"], "lat": [10.0], "lon": [70.0],
                                                      "basin": ["Some basin"]})], ignore_index=True)
    context = pd.DataFrame({"station_id": ids if with_context else ids[:3], "utm_epsg": 32643,
                            "district": "D", "nearest_gpi_km": rng.uniform(0, 20, len(ids)) if with_context
                            else rng.uniform(0, 20, 3),
                            "lu_urban_500m": (effect + rng.normal(0, .3, n_stations)) if with_context
                            else effect[:3]})
    return samples, stations, context


@pytest.fixture
def frame():
    samples, stations, context = fake_tables()
    return ex.assemble(samples, stations, context)


# ---------------------------------------------------------------- labels
def test_labels_and_binary_rule(frame):
    assert set(frame["y_five_band"]) <= set(ex.BAND_ORDER)
    good = frame["band"].isin(["Excellent", "Good"])
    assert (frame.loc[good, "y_binary"] == ex.ACCEPTABLE).all()
    assert (frame.loc[~good, "y_binary"] == ex.POOR_OR_WORSE).all()


def test_unknown_band_and_band_wqi_mismatch_are_refused():
    samples, stations, context = fake_tables(n_stations=6, per=5)
    bad = samples.copy()
    bad.loc[0, "band"] = "Terrible"
    with pytest.raises(ValueError, match="unknown band"):
        ex.assemble(bad, stations, context)
    bad = samples.copy()
    i = bad.index[bad["wqi"] > 60][0]
    bad.loc[i, "band"] = "Good"                  # wqi above 50 but labelled acceptable
    with pytest.raises(ValueError, match="disagrees"):
        ex.assemble(bad, stations, context)


def test_station_context_columns_that_are_not_features_are_left_out(frame):
    ctx_cols = [c for c in frame.columns if c.startswith("ctx_")]
    assert sorted(ctx_cols) == ["ctx_lu_urban_500m", "ctx_nearest_gpi_km"]   # no utm_epsg, no district


# ---------------------------------------------------------------- groups, folds, leakage
def test_colocation_groups_merge_close_stations_only():
    st = pd.DataFrame({"station_id": ["A", "B", "C", "D"], "lat": [22.0, 22.0004, 22.5, np.nan],
                       "lon": [75.0, 75.0, 75.0, np.nan]})          # A-B about 44 m apart
    g = ex.colocation_groups(st, 100.0)
    assert g["A"] == g["B"] == "A" and g["C"] == "C" and g["D"] == "D"
    assert ex.colocation_groups(st, 0.0)["B"] == "B"


def test_group_folds_never_split_a_station_and_are_repeatable(frame):
    y = frame["y_binary"].to_numpy(dtype=object)
    folds = ex.make_folds(frame, y, "group", 5)
    for tr, te in folds:
        assert not set(frame["station_id"].iloc[tr]) & set(frame["station_id"].iloc[te])
    assert sorted(np.concatenate([te for _, te in folds])) == list(range(len(frame)))
    again = ex.make_folds(frame, y, "group", 5)
    assert all((a[1] == b[1]).all() for a, b in zip(folds, again))


def test_too_few_stations_is_an_error():
    samples, stations, context = fake_tables(n_stations=3, per=5)
    df = ex.assemble(samples, stations, context)
    with pytest.raises(ValueError, match="station groups"):
        ex.make_folds(df, df["y_binary"].to_numpy(dtype=object), "group", 5)


def test_leakage_check_raises_and_is_wired_into_the_run(frame):
    y = frame["y_binary"].to_numpy(dtype=object)
    folds = ex.make_folds(frame, y, "random", 5)       # random folds put stations on both sides
    with pytest.raises(ex.LeakageError):
        ex.check_no_overlap(frame, *folds[0], fold=0)
    rows = np.ones(len(frame), dtype=bool)
    with pytest.raises(ex.LeakageError):               # a group experiment handed leaky folds
        ex.run_experiment(frame, y, folds, ex.EXPERIMENTS["E1"], rows, ["Acceptable", "Poor-or-worse"],
                          ex.make_models())


# ---------------------------------------------------------------- pipeline
def test_preprocessing_is_fitted_on_the_training_rows_only(frame):
    num = ["ph", "ec_us_cm"]
    tr, te = np.arange(0, 400), np.arange(400, 600)
    X, y = frame[num], frame["y_binary"].to_numpy(dtype=object)
    te_changed = X.iloc[te].copy()
    te_changed["ph"] = 1000.0
    pipe = ex.build_pipeline(num, [], ex.make_models()["logreg"]).fit(X.iloc[tr], y[tr])
    scaler = pipe.named_steps["prep"].named_transformers_["num"].named_steps["scale"]
    assert scaler.mean_[0] == pytest.approx(X["ph"].iloc[tr].mean())
    pipe.predict(te_changed)                           # predicting must not refit anything
    assert scaler.mean_[0] == pytest.approx(X["ph"].iloc[tr].mean())


def test_all_empty_column_is_dropped_and_reported(frame):
    num, cat, dropped = ex.resolve_columns(ex.EXPERIMENTS["E1"], frame, np.ones(len(frame), bool))
    assert "tds_mg_l" in dropped and "tds_mg_l" not in num      # fake data has no TDS, like CPCB events
    num, cat, dropped = ex.resolve_columns(ex.EXPERIMENTS["E3"], frame, np.ones(len(frame), bool))
    assert "basin" in dropped and cat == []                     # CPCB basin is empty in the data cards


# ---------------------------------------------------------------- full run
def test_majority_baseline_matches_the_formula(frame):
    cpcb, ext, _ = ex.split_sources(frame)
    res, _ = ex.run_all(cpcb, ext, targets=("binary",), experiments=("E1",), n_splits=4)
    maj = res["targets"]["binary"]["experiments"]["E1"]["models"]["majority"]
    checked = 0
    for f in maj["folds"]:
        counts = f["test_class_counts"]
        if all(v > 0 for v in counts.values()):
            p = max(counts.values()) / sum(counts.values())
            assert f["macro_f1"] == pytest.approx(p / (1 + p))       # F1 of the majority class, 0 for the other
            checked += 1
    assert checked >= 1


def test_e2_and_e4_share_folds_and_rows_and_pair_up():
    samples, stations, context = fake_tables()
    samples.loc[samples.index[:60], "rain_30d"] = np.nan             # rows E4 cannot use
    df = ex.assemble(samples, stations, context)
    cpcb, ext, _ = ex.split_sources(df)
    res, _ = ex.run_all(cpcb, ext, targets=("binary",), experiments=("E2", "E4"), n_splits=4)
    t = res["targets"]["binary"]
    assert t["experiments"]["E2"]["n_rows"] == len(cpcb)
    assert t["experiments"]["E4"]["n_rows"] == len(cpcb) - 60
    assert t["experiments"]["E2_matched"]["n_rows"] == t["experiments"]["E4"]["n_rows"]
    for m in ex.MODEL_NAMES:
        e2 = {f["fold"]: f["fold_id"] for f in t["experiments"]["E2_matched"]["models"][m]["folds"]}
        e4 = {f["fold"]: f["fold_id"] for f in t["experiments"]["E4"]["models"][m]["folds"]}
        assert e2 == e4
        assert len(t["paired_E2_vs_E4"][m]["diff_per_fold"]) == len(e4)


def test_paired_comparison_values_and_refusal():
    def run(scores, ids):
        return {"folds": [{"fold": i, "fold_id": ids[i], "macro_f1": s} for i, s in enumerate(scores)]}
    ids = list("abcde")
    out = ex.paired_fold_comparison(run([.5, .6, .7, .6, .5], ids), run([.6, .6, .8, .7, .45], ids))
    assert out["diff_per_fold"] == pytest.approx([.1, 0, .1, .1, -.05])
    assert out["mean_diff"] == pytest.approx(0.05) and out["folds_b_better"] == 3
    assert out["smallest_possible_p"] == pytest.approx(2 / 2 ** 5)
    with pytest.raises(ValueError, match="same test rows"):
        ex.paired_fold_comparison(run([.5] * 5, ids), run([.5] * 5, list("abcdx")))


def test_target_recommendation_follows_station_support():
    thin = [{"class": "Poor", "n": 900, "station_groups": 20, "test_rows_per_fold": [5, 5, 5, 5, 5],
             "in_every_test_fold": True, "enough_station_groups": True},
            {"class": "Unfit", "n": 288, "station_groups": 2, "test_rows_per_fold": [0, 288, 0, 0, 0],
             "in_every_test_fold": False, "enough_station_groups": False}]
    assert ex.recommend_target(thin)["target"] == "binary"
    assert ex.recommend_target(thin[:1])["target"] == "five_band"


def test_nwmp_rows_are_scored_separately_and_unseen_stations_are_split_out():
    samples, stations, context = fake_tables(nwmp=True)
    df = ex.assemble(samples, stations, context)
    cpcb, ext, other = ex.split_sources(df)
    assert len(ext) == 20 and other == 0
    res, finals = ex.run_all(cpcb, ext, targets=("binary",), experiments=("E2",), n_splits=4, fit_finals=True)
    sub = res["targets"]["binary"]["external"]["E2"]["nwmp2024_physico"]
    assert sub["all_labelled"]["n"] == 20
    assert sub["complete_case"]["n"] == 20
    assert sub["complete_case_unseen_station"]["n"] == 10            # only the N01 rows
    assert set(sub["complete_case"]["models"]) == set(ex.MODEL_NAMES)
    assert ("binary", "E2", "rf") in finals


def test_report_text_and_json_are_produced(frame):
    cpcb, ext, _ = ex.split_sources(frame)
    res, _ = ex.run_all(cpcb, ext, experiments=("E0", "E1"), n_splits=4)
    text = ex.format_report(res)
    assert "TARGET: binary" in text and "confusion matrix" in text and "nothing to score separately" in text
    import json
    json.dumps(ex._clean(res))                                       # no NaN / numpy leaks


# ---------------------------------------------------------------- against the real schema
@pytest.fixture
def db():
    psycopg = pytest.importorskip("psycopg")
    url = os.environ.get("DATABASE_URL")
    if not url:
        pytest.skip("DATABASE_URL is not set")
    name = "t_" + uuid.uuid4().hex
    with psycopg.connect(url, autocommit=True) as con:
        con.execute(f"CREATE SCHEMA {name}")
        try:
            con.execute(f"SET search_path TO {name}")
            con.execute((ROOT / "db" / "schema.sql").read_text(encoding="utf-8"))
            yield con
        finally:
            con.execute(f"DROP SCHEMA {name} CASCADE")


def test_database_round_trip_and_model_run_logging(db):
    samples, stations, context = fake_tables(n_stations=10, per=12, nwmp=False)
    version = DEFAULT_METHOD.version
    for r in stations.itertuples():
        db.execute("INSERT INTO station (station_id, name, lat, lon) VALUES (%s, %s, %s, %s)",
                   (r.station_id, r.station_id, r.lat, r.lon))
    for r in context.itertuples():
        db.execute("INSERT INTO station_context (station_id, utm_epsg, district, nearest_gpi_km, lu_urban_500m) "
                   "VALUES (%s, 32643, 'D', %s, %s)",
                   (r.station_id, r.nearest_gpi_km, float(np.clip(r.lu_urban_500m, 0, 1))))   # a share is 0..1
    # every row gets its own date (the unique key is station, date, year, stat, source)
    dates = pd.date_range("2018-01-01", periods=int(samples.groupby("station_id").size().max()))
    counter = {}
    for r in samples.itertuples():
        k = counter[r.station_id] = counter.get(r.station_id, -1) + 1
        d = dates[k]
        sid = db.execute(
            "INSERT INTO sample (station_id, sample_date, year, stat, source, ph, do_mg_l, bod_mg_l, ec_us_cm, "
            "temp_c, nitrate_mg_l, fecal_coliform) VALUES (%s, %s, %s, 'inst', %s, %s, %s, %s, %s, %s, %s, %s) "
            "RETURNING sample_id", (r.station_id, d.date(), d.year, ex.CPCB_SOURCE, r.ph, r.do_mg_l, r.bod_mg_l,
                                    r.ec_us_cm, r.temp_c, r.nitrate_mg_l, r.fecal_coliform)).fetchone()[0]
        db.execute("INSERT INTO wqi_result (sample_id, wqi, band, params_used, method_version) "
                   "VALUES (%s, %s, %s, %s, %s)", (sid, r.wqi, r.band, ["ph", "do", "bod"], version))
        db.execute("INSERT INTO sample_context (sample_id, rain_7d, rain_30d, rain_90d) VALUES (%s, %s, %s, %s)",
                   (sid, r.rain_7d, r.rain_30d, r.rain_90d))
    db.execute("INSERT INTO sample (station_id, year, stat, source, ph) VALUES ('S00', 2024, 'min', "
               "'nwmp2024_physico', 7.0)")                                    # unlabelled: must not appear

    s, st, c = ex.load_tables(db, version)
    assert len(s) == len(samples) and set(c.columns) >= {"utm_epsg", "nearest_gpi_km"}
    df = ex.assemble(s, st, c)
    cpcb, ext, _ = ex.split_sources(df)
    assert len(cpcb) == len(samples) and ext.empty
    assert context_ok(cpcb)

    res, finals = ex.run_all(cpcb, ext, targets=("binary",), experiments=("E1", "E4"), n_splits=3,
                             fit_finals=True, meta={"method_version": version})
    n = ex.log_runs(db, res, finals, None)
    assert n == 2 * len(ex.MODEL_NAMES)
    row = db.execute("SELECT experiment, split_scheme, metrics_json->>'target' FROM model_run "
                     "WHERE experiment = 'E4' AND metrics_json->>'model' = 'rf'").fetchone()
    assert row[0] == "E4" and row[1].startswith("GroupKFold") and row[2] == "binary"


def context_ok(cpcb):
    return bool(ex.context_complete(cpcb).all())
