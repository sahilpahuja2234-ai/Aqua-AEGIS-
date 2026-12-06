"""Tests for ml/wqi_pipeline.py against a real PostgreSQL built from db/schema.sql.

Run:  DATABASE_URL=postgresql://... python -m pytest tests/test_wqi_pipeline.py -v
Uses a throwaway PostgreSQL schema, so your tables are not touched. All values are fixtures.
"""
import os
import uuid
from pathlib import Path

import psycopg
import pytest

from aqua.wqi import DEFAULT_METHOD, compute_wqi
from ml.wqi_pipeline import audit_report, fetch_samples, write_results

SQL = (Path(__file__).parents[1] / "db" / "schema.sql").read_text(encoding="utf-8")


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
            con.execute("INSERT INTO station (station_id, name) VALUES ('S1', 'Test station')")
            yield con
        finally:
            con.rollback()
            con.execute(f"DROP SCHEMA {name} CASCADE")


def add(con, date, year, stat, source, **values):
    cols = ["station_id", "sample_date", "year", "stat", "source", *values]
    con.execute(f"INSERT INTO sample ({', '.join(cols)}) VALUES ({', '.join(['%s'] * len(cols))})",
                ["S1", date, year, stat, source, *values.values()])


@pytest.fixture
def filled(db):
    # 1 scores; 2 has no nitrate or coliform; 3 NWMP physico; 4 NWMP bacterio; 5 DO above 14.6
    add(db, "2020-01-01", 2020, "inst", "cpcb_event", ph=7.5, do_mg_l=6.0, bod_mg_l=4.0,
        nitrate_mg_l=10.0, fecal_coliform=100.0)
    add(db, "2020-02-01", 2020, "inst", "cpcb_event", ph=7.0, do_mg_l=8.0, bod_mg_l=2.0)
    add(db, None, 2024, "min", "nwmp2024_physico", ph=7.2, do_mg_l=7.0, bod_mg_l=2.0, tds_mg_l=300.0)
    add(db, None, 2024, "max", "nwmp2024_bacterio", fecal_coliform=1.6e9)
    add(db, "2020-03-01", 2020, "inst", "cpcb_event", ph=7.0, do_mg_l=26.0, bod_mg_l=1.0,
        fecal_coliform=10.0)
    return db


def stored(con):
    return con.execute("SELECT sample_id, wqi, band, params_used, method_version "
                       "FROM wqi_result ORDER BY sample_id").fetchall()


def test_write_scores_only_what_the_rules_allow(filled):
    result = write_results(filled)
    assert result["scored"] == 1 and result["samples"] == 5
    assert result["skipped"] == {"insufficient_params": 3, "suspicious_value": 1}
    (sample_id, wqi, band, params, version), = stored(filled)
    expected = compute_wqi({"ph": 7.5, "do": 6.0, "bod": 4.0, "nitrate": 10.0 * 4.4268,
                            "coliform": 100.0})                  # nitrate is stored as N
    assert wqi == pytest.approx(expected.wqi) and band == expected.band
    assert params == ["ph", "do", "bod", "nitrate", "coliform"]
    assert version == DEFAULT_METHOD.version


def test_write_twice_changes_nothing(filled):
    write_results(filled)
    first = stored(filled)
    write_results(filled)
    assert stored(filled) == first


def test_dry_run_writes_nothing(filled):
    assert write_results(filled, dry_run=True)["scored"] == 1
    assert stored(filled) == []


def test_a_sample_that_stops_scoring_loses_its_old_result(filled):
    write_results(filled)
    filled.execute("UPDATE sample SET do_mg_l = 26 WHERE ph = 7.5")      # now above 14.6
    assert write_results(filled)["removed_stale"] == 1
    assert stored(filled) == []


def test_changed_value_updates_the_stored_score(filled):
    write_results(filled)
    old = stored(filled)[0][1]
    filled.execute("UPDATE sample SET bod_mg_l = 1.0 WHERE ph = 7.5")
    write_results(filled)
    assert stored(filled)[0][1] < old


def test_audit_report_runs_on_the_database_rows(filled):
    text = audit_report(fetch_samples(filled))
    for expected in ("cpcb_event", "nwmp2024_physico", "nwmp2024_bacterio", "insufficient_params",
                     "suspicious_value", "ph+do+bod+nitrate+coliform", "q cap 1000 (decided)",
                     "DO above 14.6", DEFAULT_METHOD.version):
        assert expected in text, expected


def test_audit_report_on_an_empty_table(db):
    assert "No rows" in audit_report(fetch_samples(db))
