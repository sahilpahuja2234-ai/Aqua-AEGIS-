"""start.py checks that need no running services (database tests skip without DATABASE_URL)."""
import os

import pytest

import start


def names(**kw):
    return [n for n, _ in start.commands(**kw)]


def test_start_order_and_optional_processes():
    assert names(lan=False, sim=False, model=False) == ["ingest", "monitor", "dashboard"]
    assert names(lan=False, sim=True, model=True) == \
        ["ingest", "monitor", "inference", "dashboard", "simulator"]


def test_local_only_unless_lan():
    for lan, host in ((False, "127.0.0.1"), (True, "0.0.0.0")):
        cmds = dict(start.commands(lan, False, False))
        assert host in cmds["ingest"] and host in cmds["dashboard"]


def test_simulator_refused_next_to_real_readings(db):
    db.execute("INSERT INTO sensor_reading (device_id, ts_device, fw_version) "
               "VALUES ('node-01', now(), '0.2.0')")
    with pytest.raises(start.StartError, match="real node readings"):
        start.prepare_database(os.environ["DATABASE_URL"], init_db=False, sim=True)


def test_without_a_model_inference_is_skipped(db):
    assert start.prepare_database(os.environ["DATABASE_URL"], False, False) is False