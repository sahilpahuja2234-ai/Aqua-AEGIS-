"""The node firmware's payload against ingest/app.py (Member 4, prompt 4B).

The JSON keys are read from firmware/aqua_node/src/main.cpp, so a renamed
field fails here. The posted values are made-up fixtures in the firmware's
shape: integer epoch ts, null where the node has no calibration, volts at
the ADS1115 inputs. Uses the team fixtures in tests/conftest.py.
"""

import re
from datetime import datetime, timezone
from pathlib import Path

from ingest.app import Reading

ROOT = Path(__file__).parents[1]
FIRMWARE = (ROOT / "firmware" / "aqua_node" / "src" / "main.cpp").read_text()
HEADERS = {"X-API-Key": "test-key-not-a-secret"}       # conftest.KEY


def firmware_keys() -> set[str]:
    body = FIRMWARE[FIRMWARE.index("static size_t toJson"):]
    body = body[:body.index("\n}\n")]
    keys = set(re.findall(r'doc\["(\w+)"\]', body))
    keys |= set(re.findall(r'putNumber\(doc, "(\w+)"', body))
    return keys


def payload(ts: int, **over) -> dict:
    """What the node sends before pH/EC calibration: ph, ec_us_cm null."""
    p = {"device_id": "node-01", "ts": ts, "temp_c": 26.31, "ph": None,
         "ec_us_cm": None, "turb_ntu": None, "v_ph": 1.4213, "v_tds": 0.6102,
         "v_turb": 2.8875, "rssi": -61, "uptime_s": 3600, "fw": "0.4.0"}
    p.update(over)
    return p


def test_firmware_sends_exactly_the_fields_ingestion_reads():
    assert firmware_keys() == set(Reading.model_fields)


def test_firmware_sends_ts_as_integer_epoch_seconds():
    assert 'doc["ts"] = (int64_t)r.ts;' in FIRMWARE


def test_uncalibrated_reading_is_stored_with_no_cal_flags(client, db):
    now = int(datetime.now(timezone.utc).timestamp())
    r = client.post("/ingest", json=payload(now), headers=HEADERS)
    assert r.status_code == 200 and r.json() == {"stored": True}
    row = db.execute("SELECT ts_device, v_turb, quality_flags FROM sensor_reading"
                     ).fetchone()
    assert row[0] == datetime.fromtimestamp(now, tz=timezone.utc)
    assert set(row[2]) == {"NO_CAL_PH", "NO_CAL_EC", "NO_CAL_TURB"}   # no FAULT_*
    # a retried POST from the offline buffer is harmless
    again = client.post("/ingest", json=payload(now), headers=HEADERS)
    assert again.status_code == 200 and again.json() == {"stored": False}


def test_calibrated_reading_has_only_the_turbidity_flag(client, db):
    now = int(datetime.now(timezone.utc).timestamp())
    r = client.post("/ingest", json=payload(now, ph=7.21, ec_us_cm=452.3),
                    headers=HEADERS)
    assert r.status_code == 200
    flags = db.execute("SELECT quality_flags FROM sensor_reading").fetchone()[0]
    assert flags == ["NO_CAL_TURB"]      # see INTERFACE_NOTES item 4


def test_probe_side_turbidity_volts_would_look_like_a_fault(client, db):
    """Why the node sends v_turb at the pin: 4.2 V (probe side) is above the
    3.3 V rail the server checks against."""
    now = int(datetime.now(timezone.utc).timestamp())
    client.post("/ingest", json=payload(now, v_turb=4.2), headers=HEADERS)
    flags = db.execute("SELECT quality_flags FROM sensor_reading").fetchone()[0]
    assert "FAULT_TURB" in flags


def test_old_buffered_reading_gets_422_so_the_node_drops_it(client, db):
    week_old = int(datetime.now(timezone.utc).timestamp()) - 8 * 86400
    r = client.post("/ingest", json=payload(week_old), headers=HEADERS)
    assert r.status_code == 422          # firmware logs and pops 422 lines


def test_iso_timestamp_is_refused(client, db):
    r = client.post("/ingest", json=payload("2026-12-07T10:15:00Z"), headers=HEADERS)
    assert r.status_code == 422
