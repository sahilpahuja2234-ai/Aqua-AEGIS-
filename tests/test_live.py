"""E2-live training and the inference worker. ALL DATA IS SYNTHETIC: it proves the mechanics only;
no score or limit here says anything about water.

  python -m pytest tests/test_live.py -v                              (pure tests)
  DATABASE_URL=postgresql://... python -m pytest tests/test_live.py -v   (adds the end-to-end test)
"""
from datetime import datetime, timedelta, timezone

import numpy as np
import pandas as pd
import pytest

from aqua import features as fx
from aqua.wqi import DEFAULT_METHOD, band_for
from ml import experiments as ex
from ml import train_live
from workers import inference

T0 = datetime(2026, 12, 1, 6, 0, tzinfo=timezone.utc)


@pytest.fixture(autouse=True)
def small_forest(monkeypatch):
    monkeypatch.setattr(ex, "RF_TREES", 15)


def fake_rows(signal, n_stations=20, per=30, seed=0):
    """signal=True: EC depends on the class. False: features are pure noise."""
    rng = np.random.default_rng(seed)
    rows = []
    for i in range(n_stations):
        for j in range(per):
            poor = rng.random() < 0.6
            wqi = rng.uniform(55, 90) if poor else rng.uniform(20, 49)
            rows.append({"station_id": f"S{i:02d}", "group": f"S{i:02d}", "sample_id": i * per + j + 1,
                         "year": 2020, "temp_c": np.nan, "turbidity_ntu": np.nan,
                         "ph": rng.normal(7.5, 0.3), "wqi": wqi, "band": band_for(wqi),
                         "ec_us_cm": rng.normal(800 if poor and signal else 400, 80),
                         "y_binary": ex.POOR_OR_WORSE if poor else ex.ACCEPTABLE})
    return pd.DataFrame(rows)


def test_empty_temperature_and_turbidity_are_dropped():
    feats, fill = fx.choose_features(fake_rows(True))
    assert feats == ["ph", "ec_us_cm"] and fill["temp_c"] == 0


@pytest.mark.parametrize("signal", [True, False])
def test_verdict(signal):
    _, summary = train_live.train(fake_rows(signal))
    assert summary["beats_majority"] is signal
    assert ("does NOT beat" in train_live.report(summary)) is (not signal)


def test_guards_flag_what_training_never_saw():
    bundle, _ = train_live.train(fake_rows(True))
    typical = {"ph": 7.5, "ec_us_cm": 400.0}
    assert inference.predict_window(typical, bundle)[0] == ex.ACCEPTABLE
    cls, proba, why = inference.predict_window({"ph": 7.5, "ec_us_cm": 5000.0}, bundle)
    assert cls is None and proba is None and "range:ec_us_cm" in why


def test_only_flags_about_used_features_block_a_reading():
    feats = ["ph", "ec_us_cm"]                       # model trained without temp and turbidity
    assert fx.blocking_flags(["NO_CAL_TURB"], feats) == []
    assert fx.blocking_flags(["FAULT_TEMP", "STUCK_TURB"], feats) == []
    assert fx.blocking_flags(["NO_CAL_TURB", "RANGE_EC"], feats) == ["RANGE_EC"]
    assert fx.blocking_flags(["NO_CAL_PH"], feats) == ["NO_CAL_PH"]
    assert fx.blocking_flags(["CAL_EXPIRED"], feats) == ["CAL_EXPIRED"]   # names no parameter
    assert fx.blocking_flags(["NO_CAL_TURB"], feats + ["turbidity_ntu"]) == ["NO_CAL_TURB"]
    assert fx.blocking_flags([], feats) == [] and fx.blocking_flags(None, feats) == []


def test_median_needs_enough_complete_readings():
    r = {"ph": 7.0, "ec_us_cm_25c": 400.0}
    assert fx.window_median([r] * 7, ["ph", "ec_us_cm"]) is None
    assert fx.window_median([r] * 7 + [{**r, "ph": 9.9}], ["ph", "ec_us_cm"])["ph"] == 7.0


@pytest.mark.parametrize("classes, n_changes", [
    ("AAAPP", 0), ("AAAPPP", 1), ("AAAPPAPP", 0), ("AAAPP-P", 0), ("PPPP", 0), ("AAAPPPAAA", 2)])
def test_change_needs_three_adjacent_windows(classes, n_changes):
    history = [(T0 + timedelta(minutes=15 * i), None if c == "-" else c) for i, c in enumerate(classes)]
    assert len(fx.confirmed_changes(history)) == n_changes


def test_a_time_gap_restarts_the_count():
    minutes = [0, 15, 30, 45, 60, 90]
    history = [(T0 + timedelta(minutes=m), c) for m, c in zip(minutes, "AAAPPP")]
    assert fx.confirmed_changes(history) == []


def test_end_to_end(db, monkeypatch, tmp_path, capsys):
    data = fake_rows(True)
    for sid in data["station_id"].unique():
        db.execute("INSERT INTO station (station_id, name) VALUES (%s, %s)", (sid, sid))
    for i, r in enumerate(data.itertuples()):
        sample_id = db.execute(
            "INSERT INTO sample (station_id, sample_date, year, stat, ph, ec_us_cm, source) VALUES "
            "(%s, %s, 2020, 'inst', %s, %s, 'cpcb_event') RETURNING sample_id",
            (r.station_id, datetime(2020, 1, 1) + timedelta(days=i % 30), r.ph, r.ec_us_cm)).fetchone()[0]
        db.execute("INSERT INTO wqi_result VALUES (%s, %s, %s, '{ph}', %s)",
                   (sample_id, r.wqi, r.band, DEFAULT_METHOD.version))
    monkeypatch.chdir(tmp_path)
    assert train_live.main([]) == 0
    assert "BEATS the majority" in capsys.readouterr().out

    def send(window, ec, flags="{}"):
        for minute in range(15):
            db.execute("INSERT INTO sensor_reading (device_id, ts_device, ph, ec_us_cm_25c, "
                       "fw_version, quality_flags) VALUES ('node-01', %s, 7.5, %s, 'sim-0.1', %s)",
                       (T0 + timedelta(minutes=15 * window + minute), ec, flags))

    for w, ec in enumerate([400, 400, 400, 800, 800, 800, 5000]):
        send(w, ec)
    send(7, 400, "{RANGE_EC}")                      # flagged readings never reach the model
    send(8, 400, "{NO_CAL_TURB}")                   # real node: turb_ntu null, not a feature here
    argv = ["--once", "--lookback-hours", "100000"]  # fixture dates are fixed, so look far back
    assert inference.main(argv) == 0
    assert inference.main(argv) == 0                 # running again adds nothing
    preds = db.execute("SELECT pred_class, ood_flag FROM live_prediction ORDER BY reading_id").fetchall()
    assert preds == [(ex.ACCEPTABLE, False)] * 3 + [(ex.POOR_OR_WORSE, False)] * 3 + [(None, True)] \
        + [(ex.ACCEPTABLE, False)]
    events = db.execute("SELECT kind, details->>'direction' FROM sensor_event").fetchall()
    assert events == [("screening_change", "worse")]


def test_worker_refuses_a_model_without_skill(db, monkeypatch, tmp_path):
    bundle, summary = train_live.train(fake_rows(False))
    monkeypatch.chdir(tmp_path)
    with db.transaction():
        train_live.register(db, bundle, summary)
    assert inference.main(["--once"]) == 1
    assert inference.main(["--once", "--allow-no-skill"]) == 0
