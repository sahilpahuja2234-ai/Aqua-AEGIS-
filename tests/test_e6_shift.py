"""E6. ALL DATA IS MADE UP: it proves the mechanics only and says nothing about water.

  python -m pytest tests/test_e6_shift.py -v       (end-to-end tests also need DATABASE_URL)
"""
import math
from datetime import datetime, timedelta, timezone

import pandas as pd
import pytest

from ml import e6_shift as e6
from ml import experiments as ex
from ml import train_live
from tests.test_live import fake_rows
from workers import inference

T0 = datetime(2026, 12, 1, 4, 30, tzinfo=timezone.utc)      # 10:00 in India


def test_wilson_against_published_values():
    lo, hi = e6.wilson(8, 10)
    assert (round(lo, 4), round(hi, 4)) == (0.4902, 0.9433)
    lo, hi = e6.wilson(0, 10)
    assert lo == 0 and round(hi, 4) == 0.2775
    assert all(math.isnan(v) for v in e6.wilson(0, 0))


def test_outside_range_counts_and_limits_are_inside():
    node = pd.DataFrame({"ph": [6.0, 7.0, 8.0, 9.0, None]})
    t = e6.outside_table({"readings": node}, {"ph": [7.0, 8.0]}).set_index("feature")
    assert tuple(t.loc["ph", ["n", "n_below", "n_above", "n_outside"]]) == (4, 1, 1, 2)
    assert t.loc["ph", "share_outside"] == 0.5


def test_no_node_data_is_reported_not_crashed():
    train = pd.DataFrame({"ph": [7.0, 7.5]})
    t = e6.ks_table(train, {"readings": pd.DataFrame({"ph": []}, dtype=float)}, ["ph"])
    assert t.loc[0, "n_node"] == 0 and t.loc[0, "status"].startswith("not computed")


def grab(taken, **values):
    row = {"grab_id": "G", "device_id": "node-01", "taken_at": taken, "ph": 7.0, "do_mg_l": 8.0,
           "bod_mg_l": 1.0, "nitrate_mg_l": 1.0, "fecal_coliform": 10.0, "tds_mg_l": None}
    return pd.DataFrame([{**row, **values}])


def pred(minutes, cls="Acceptable", ood=False):
    return {"start": T0 + timedelta(minutes=minutes), "pred_class": None if ood else cls,
            "pred_proba": None, "ood": ood}


def test_same_indian_clock_hour_and_nearest_window():
    preds = [pred(-15, "Poor-or-worse"), pred(15), pred(45, "Poor-or-worse")]
    row = e6.match_grab(grab(T0 + timedelta(minutes=2)), preds, "binary").iloc[0]
    # 09:45 window is closer in time, but it belongs to the previous hour
    assert row["live_class"] == "Acceptable" and row["compared"] and row["agree"]
    later = e6.match_grab(grab(T0 + timedelta(hours=3)), preds, "binary").iloc[0]
    assert later["live_status"] == "no prediction in the same hour" and not later["compared"]


def test_out_of_range_is_not_swapped_for_another_window():
    row = e6.match_grab(grab(T0 + timedelta(minutes=5)), [pred(0, ood=True), pred(30)],
                        "binary").iloc[0]
    assert row["live_status"].startswith("out of range") and not row["compared"]


def test_report_lab_list_alone_gives_no_reference_class():
    """Report 9.5 lists pH, EC, turbidity, DO, BOD: the WQI rule also needs nitrate or coliform."""
    row = e6.match_grab(grab(T0, nitrate_mg_l=None, fecal_coliform=None), [pred(0)],
                        "binary").iloc[0]
    assert row["reference_status"] == "insufficient_params" and not row["compared"]


def test_times_need_an_offset():
    with pytest.raises(e6.E6Error):
        e6._aware("2026-12-07 10:20")


@pytest.fixture
def trained(db, monkeypatch, tmp_path):
    monkeypatch.setattr(ex, "RF_TREES", 15)
    data = fake_rows(True)
    for sid in data["station_id"].unique():
        db.execute("INSERT INTO station (station_id, name) VALUES (%s, %s)", (sid, sid))
    for i, r in enumerate(data.itertuples()):
        sample_id = db.execute(
            "INSERT INTO sample (station_id, sample_date, year, stat, ph, ec_us_cm, source) VALUES "
            "(%s, %s, 2020, 'inst', %s, %s, 'cpcb_event') RETURNING sample_id",
            (r.station_id, datetime(2020, 1, 1) + timedelta(days=i % 30), r.ph, r.ec_us_cm)
        ).fetchone()[0]
        db.execute("INSERT INTO wqi_result VALUES (%s, %s, %s, '{ph}', %s)",
                   (sample_id, r.wqi, r.band, e6.DEFAULT_METHOD.version))
    monkeypatch.chdir(tmp_path)
    assert train_live.main([]) == 0
    return db


def send(db, window, ec, fw="0.2.0", flags="{}"):
    for minute in range(15):
        db.execute("INSERT INTO sensor_reading (device_id, ts_device, ph, ec_us_cm_25c, "
                   "fw_version, quality_flags) VALUES ('node-01', %s, 7.5, %s, %s, %s)",
                   (T0 + timedelta(minutes=15 * window + minute), ec, fw, flags))


def test_end_to_end(trained, tmp_path):
    send(trained, 0, 400)                               # 10:00 hour: in range
    send(trained, 4, 5000)                              # 11:00 hour: outside training
    send(trained, 8, 400, flags="{RANGE_EC}")
    send(trained, 12, 400, fw="sim-0.1")
    assert inference.main(["--once", "--lookback-hours", "100000"]) == 0
    csv = tmp_path / "grab.csv"
    lines = ["grab_id,device_id,taken_at,ph,do_mg_l,bod_mg_l,nitrate_mg_l,fecal_coliform"]
    lines += [f"G{h},node-01,2026-12-01T{h}:05+05:30,7,8,1,1,10" for h in (10, 11, 14)]
    csv.write_text("\n".join(lines) + "\n")
    out = tmp_path / "out"
    assert e6.main(["--grab", str(csv), "--out", str(out), "--since",
                    "2026-12-01T00:00+05:30"]) == 0

    excl = pd.read_csv(out / "exclusions.csv").set_index("item")["n"]
    assert excl["readings in the chosen period"] == 60 and excl["readings used"] == 30
    assert excl["excluded: simulator row"] == 15 and excl["excluded: quality flag"] == 15
    outside = pd.read_csv(out / "outside_range.csv")
    ec = outside[(outside.feature == "ec_us_cm") & (outside.node_level == "readings")].iloc[0]
    assert ec["n"] == 30 and ec["n_outside"] == 15
    matches = pd.read_csv(out / "grab_matches.csv").set_index("grab_id")
    assert matches.loc["G10", "compared"] and not matches.loc["G11", "compared"]
    assert matches.loc["G14", "live_status"] == "no prediction in the same hour"
    agreement = pd.read_csv(out / "agreement.csv").set_index("subset")
    assert agreement.loc["all compared samples", "n"] == 1
    assert (out / "e6_shift.md").exists()


def test_runs_before_any_node_data_exists(trained, tmp_path):
    assert e6.main(["--out", "out"]) == 0
    assert pd.read_csv("out/ks.csv")["n_node"].sum() == 0


def test_stops_if_training_data_changed(trained, capsys):
    trained.execute("DELETE FROM sample WHERE sample_id = 1")
    assert e6.main(["--out", "out"]) == 1
    assert "training data changed" in capsys.readouterr().err
