"""Builds db/schema.sql inside a throwaway PostgreSQL schema, then drops it.

Run:  DATABASE_URL=postgresql://... python -m pytest tests/test_schema.py -v
Your existing tables are not touched. All values below are test fixtures.
"""
import os
import uuid
from pathlib import Path

import psycopg
import pytest

SQL = (Path(__file__).parents[1] / "db" / "schema.sql").read_text(encoding="utf-8")
TABLES = {
    "station", "sample", "wqi_result", "station_context", "model_run",
    "station_prediction", "sample_context", "device", "device_calibration", "sensor_reading",
    "sensor_event", "test_event_log", "live_prediction", "device_spatial_features",
    "device_maintenance",
}


@pytest.fixture
def db():
    url = os.environ.get("DATABASE_URL")
    if not url:
        pytest.skip("DATABASE_URL is not set")
    name = "t_" + uuid.uuid4().hex
    with psycopg.connect(url, autocommit=True) as con:
        con.execute(f"CREATE SCHEMA {name}")
        try:
            con.execute(f"SET search_path TO {name}")
            con.execute(SQL)
            yield con
        finally:
            con.rollback()
            con.execute(f"DROP SCHEMA {name} CASCADE")


def columns(con, table):
    rows = con.execute(
        "SELECT column_name FROM information_schema.columns "
        "WHERE table_schema = current_schema() AND table_name = %s "
        "ORDER BY ordinal_position", (table,))
    return [r[0] for r in rows]


def test_all_tables_and_node_exist(db):
    rows = db.execute("SELECT tablename FROM pg_tables WHERE schemaname = current_schema()")
    assert {r[0] for r in rows} == TABLES
    assert db.execute("SELECT device_id FROM device").fetchall() == [("node-01",)]


def test_sensor_reading_columns(db):
    assert columns(db, "sensor_reading") == [
        "reading_id", "device_id", "ts_device", "ts_server", "temp_c", "ph",
        "ec_us_cm_25c", "turbidity_ntu", "v_ph", "v_tds", "v_turb", "rssi",
        "uptime_s", "fw_version", "quality_flags"]


def test_retried_reading_is_stored_once(db):
    q = ("INSERT INTO sensor_reading (device_id, ts_device) VALUES ('node-01', %s) "
         "ON CONFLICT (device_id, ts_device) DO NOTHING")
    assert db.execute(q, ("2026-01-01T00:00:00Z",)).rowcount == 1
    assert db.execute(q, ("2026-01-01T00:00:00Z",)).rowcount == 0


def test_unknown_device_is_refused(db):
    with pytest.raises(psycopg.errors.ForeignKeyViolation):
        db.execute("INSERT INTO sensor_reading (device_id, ts_device) VALUES ('node01', now())")


def add_station(db):
    db.execute("INSERT INTO station (station_id, name) VALUES ('TEST', 'test fixture')")


def test_annual_row_cannot_be_loaded_twice(db):
    add_station(db)
    q = "INSERT INTO sample (station_id, year, stat, source) VALUES ('TEST', 2022, %s, 'fixture')"
    db.execute(q, ("min",))
    db.execute(q, ("max",))
    with pytest.raises(psycopg.errors.UniqueViolation):
        db.execute(q, ("min",))


@pytest.mark.parametrize("values", [
    "(NULL, 2022, 'mean')",          # unknown stat
    "('2021-06-01', 2022, 'inst')",  # year contradicts date
])
def test_bad_sample_is_refused(db, values):
    add_station(db)
    with pytest.raises(psycopg.errors.CheckViolation):
        db.execute("INSERT INTO sample (station_id, sample_date, year, stat, source) "
                   f"SELECT 'TEST', v.d::date, v.y, v.s, 'fixture' FROM (VALUES {values}) v(d, y, s)")


@pytest.mark.parametrize("table, script", [("sample_context", "add_sample_context.sql"),
                                           ("device_maintenance", "add_device_maintenance.sql")])
def test_add_scripts_restore_the_table_on_an_older_database(db, table, script):
    """An older database without the table gets the same columns as db/schema.sql, twice safely."""
    expected = columns(db, table)
    db.execute(f"DROP TABLE {table}")
    sql = (Path(__file__).parents[1] / "db" / script).read_text(encoding="utf-8")
    db.execute(sql)
    db.execute(sql)
    assert columns(db, table) == expected
