"""Tests for POST /ingest (report 7.3). Every value is a made-up fixture.

Run:  DATABASE_URL=postgresql://... python -m pytest tests/test_ingest.py -v
"""
import time
from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient

from aqua import config
from ingest import app as ingest_app
from ingest.app import Reading, app, quality_flags
from tests.conftest import KEY


def body(**changes):
    """A clean reading from one minute ago: every channel present, nothing out of range."""
    row = {"device_id": "node-01", "ts": int(time.time()) - 60, "temp_c": 26.4, "ph": 7.31,
           "ec_us_cm": 412.0, "turb_ntu": 3.8, "v_ph": 1.612, "v_tds": 0.421, "v_turb": 2.1,
           "rssi": -61, "uptime_s": 86400, "fw": "0.2.0"}
    row.update(changes)
    return {k: v for k, v in row.items() if v is not Ellipsis}


def post(client, payload, key=KEY):
    headers = {} if key is None else {"X-API-Key": key}
    return client.post("/ingest", json=payload, headers=headers)


def rows(db, columns="*"):
    return db.execute(f"SELECT {columns} FROM sensor_reading ORDER BY ts_device").fetchall()


def flags_of(db):
    return rows(db, "quality_flags")[0][0]


# ---------- authentication ----------

@pytest.mark.parametrize("key", ["wrong-key", "", None, KEY + "x"])
def test_bad_key_is_401_and_stores_nothing(client, db, key):
    assert post(client, body(), key).status_code == 401
    assert rows(db) == []


def test_key_for_another_device_is_401(client, db):
    assert post(client, body(device_id="node01")).status_code == 401   # the report's typo
    assert rows(db) == []


def test_bad_key_is_401_even_when_the_body_is_invalid(client):
    assert post(client, {"device_id": "node-01", "ts": "x"}, "wrong").status_code == 401


def test_empty_server_key_is_refused(monkeypatch):
    monkeypatch.setenv("NODE01_KEY", "")
    with pytest.raises(RuntimeError, match="NODE01_KEY"):
        config.device_keys()
    with pytest.raises(RuntimeError, match="NODE01_KEY"):
        with TestClient(app):          # the service refuses to start
            pass


# ---------- timestamp window ----------

@pytest.mark.parametrize("age", [timedelta(days=8), timedelta(days=7, seconds=1)])
def test_old_timestamp_is_422(client, db, age):
    ts = int((datetime.now(timezone.utc) - age).timestamp())
    assert post(client, body(ts=ts)).status_code == 422
    assert rows(db) == []


def test_window_edges(client, db, monkeypatch):
    now = datetime(2026, 12, 6, 12, 0, tzinfo=timezone.utc)
    monkeypatch.setattr(ingest_app, "utcnow", lambda: now)
    edge = lambda delta: int((now + delta).timestamp())
    for delta, status in [(timedelta(days=-7), 200), (timedelta(days=-7, seconds=-1), 422),
                          (timedelta(minutes=5), 200), (timedelta(minutes=5, seconds=1), 422)]:
        assert post(client, body(ts=edge(delta))).status_code == status, delta
    assert len(rows(db)) == 2


@pytest.mark.parametrize("ts", [10**20, -5, 253402300800])
def test_absurd_timestamps_are_422_not_500(client, ts):
    assert post(client, body(ts=ts)).status_code == 422


# ---------- duplicates ----------

def test_duplicate_is_ignored_but_still_200(client, db):
    first = post(client, body())
    again = post(client, body(ph=9.9))       # a retry that differs: the stored row stays
    assert (first.status_code, first.json()) == (200, {"stored": True})
    assert (again.status_code, again.json()) == (200, {"stored": False})
    assert [r[0] for r in rows(db, "ph")] == [pytest.approx(7.31)]


# ---------- plausible range ----------

@pytest.mark.parametrize("field, value, flag", [
    ("temp_c", 50.5, "RANGE_TEMP"), ("temp_c", -1.0, "RANGE_TEMP"),
    ("ph", 11.5, "RANGE_PH"), ("ph", 2.9, "RANGE_PH"),
    ("ec_us_cm", 2000.5, "RANGE_EC"), ("ec_us_cm", -1.0, "RANGE_EC"),
    ("turb_ntu", 1000.5, "RANGE_TURB"), ("turb_ntu", -0.5, "RANGE_TURB")])
def test_out_of_range_is_stored_with_a_range_flag(client, db, field, value, flag):
    assert post(client, body(**{field: value})).json() == {"stored": True}
    assert flags_of(db) == [flag]
    column = config.PAYLOAD_TO_COLUMN[field]
    assert rows(db, column)[0][0] == pytest.approx(value)      # the value is kept, not dropped


@pytest.mark.parametrize("changes", [
    dict(temp_c=0.0, ph=3.0, ec_us_cm=0.0, turb_ntu=0.0),
    dict(temp_c=50.0, ph=11.0, ec_us_cm=2000.0, turb_ntu=1000.0)])
def test_range_limits_are_inclusive(client, db, changes):
    post(client, body(**changes))
    assert flags_of(db) == []


# ---------- sensor fault and not calibrated ----------

@pytest.mark.parametrize("temp", [-127.0, 85.0])
def test_temperature_fault_values_give_only_fault_flag(client, db, temp):
    post(client, body(temp_c=temp))
    assert flags_of(db) == ["FAULT_TEMP"]


@pytest.mark.parametrize("field, volts, flag", [
    ("v_ph", 0.0, "FAULT_PH"), ("v_ph", 0.019, "FAULT_PH"),
    ("v_tds", 0.01, "FAULT_EC"), ("v_turb", 3.29, "FAULT_TURB"), ("v_turb", 3.3, "FAULT_TURB")])
def test_voltage_near_zero_or_full_scale_is_a_fault(client, db, field, volts, flag):
    post(client, body(**{field: volts}))
    assert flags_of(db) == [flag]


@pytest.mark.parametrize("field, volts", [("v_ph", 0.02), ("v_tds", 3.28), ("v_turb", 0.0200000001)])
def test_exactly_20_mv_from_the_edge_is_a_fault(field, volts):
    assert quality_flags(Reading(**body(**{field: volts}))) != []


def test_voltage_just_inside_the_margins_is_not_a_fault():
    assert quality_flags(Reading(**body(v_ph=0.021, v_tds=3.279, v_turb=1.0))) == []


@pytest.mark.parametrize("field, flag", [
    ("ph", "NO_CAL_PH"), ("ec_us_cm", "NO_CAL_EC"), ("turb_ntu", "NO_CAL_TURB"),
    ("temp_c", "FAULT_TEMP")])           # see MISSING_FLAG in aqua/config.py
def test_missing_value_is_flagged_and_stored(client, db, field, flag):
    assert post(client, body(**{field: Ellipsis})).json() == {"stored": True}
    assert flags_of(db) == [flag]
    assert rows(db, config.PAYLOAD_TO_COLUMN[field])[0][0] is None


def test_clean_reading_has_no_flags_and_maps_names_to_columns(client, db):
    ts = int(time.time()) - 60
    post(client, body(ts=ts))
    got = db.execute("SELECT device_id, ts_device, temp_c, ph, ec_us_cm_25c, turbidity_ntu, "
                     "v_ph, v_tds, v_turb, rssi, uptime_s, fw_version, quality_flags "
                     "FROM sensor_reading").fetchone()
    assert got[:2] == ("node-01", datetime.fromtimestamp(ts, tz=timezone.utc))
    assert got[2:6] == pytest.approx((26.4, 7.31, 412.0, 3.8))
    assert got[6:9] == pytest.approx((1.612, 0.421, 2.1))
    assert got[9:] == (-61, 86400, "0.2.0", [])


def test_several_problems_give_several_flags(client, db):
    post(client, body(ph=12, temp_c=85.0, v_turb=0.0, turb_ntu=Ellipsis))
    assert sorted(flags_of(db)) == ["FAULT_TEMP", "FAULT_TURB", "NO_CAL_TURB", "RANGE_PH"]


# ---------- bad input and failures ----------

@pytest.mark.parametrize("value", ["NaN", "Infinity", "-Infinity"])
def test_nan_and_infinity_are_422(client, db, value):
    raw = ('{"device_id":"node-01","ts":%d,"ph":%s}' % (int(time.time()) - 60, value)).encode()
    r = client.post("/ingest", content=raw,
                    headers={"X-API-Key": KEY, "Content-Type": "application/json"})
    assert r.status_code == 422          # the old default answer was a 500: NaN cannot be sent back
    assert rows(db) == []


def raw_post(client, extra, key=KEY):
    raw = ('{"device_id":"node-01","ts":%d,%s}' % (int(time.time()) - 60, extra)).encode()
    headers = {"Content-Type": "application/json"}
    if key is not None:
        headers["X-API-Key"] = key
    return client.post("/ingest", content=raw, headers=headers)


@pytest.mark.parametrize("extra", ['"ph": 1e39', '"v_ph": -3.5e38', '"temp_c": 1e-50',
                                   '"fw": "a\\u0000b"', '"fw": "\\ud800"', '"fw": "%s"' % ("x" * 65)])
def test_values_the_database_cannot_hold_are_422_not_500(client, db, extra):
    assert raw_post(client, extra).status_code == 422
    assert rows(db) == []


def test_malformed_json_stores_nothing(client, db):
    r = client.post("/ingest", content=b"{bad", headers={"Content-Type": "application/json"})
    assert r.status_code in (401, 422)   # FastAPI reads the JSON before the key is checked
    assert rows(db) == []


@pytest.mark.parametrize("changes", [dict(ts="yesterday"), dict(rssi=40000), dict(ph="acid"),
                                     dict(ts=Ellipsis), dict(device_id=Ellipsis)])
def test_malformed_payload_is_422(client, db, changes):
    assert post(client, body(**changes)).status_code == 422
    assert rows(db) == []


def test_database_failure_is_500_so_the_node_keeps_its_buffer(db):
    db.execute("DELETE FROM device")                      # the insert now breaks a foreign key
    r = post(TestClient(app, raise_server_exceptions=False), body())
    assert r.status_code == 500
