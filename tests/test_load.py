"""Tests for etl.load. Every value below is a made-up test fixture, not real data.

Run:  DATABASE_URL=postgresql://... python -m pytest tests -v
Database tests use a throwaway schema and are skipped without DATABASE_URL.
"""
import csv
import os
import uuid
from pathlib import Path

import psycopg
import pytest
from psycopg.conninfo import make_conninfo

from etl import nwmp
from etl.load import flag_same_location, main
from etl.rules import CPCB_PARAMS, RAIN, IssueLog

ROOT = Path(__file__).parents[1]
MEASURED = [spec[0] for spec in CPCB_PARAMS.values() if spec]
RAIN_COLUMNS = [c for pair in RAIN.values() for c in pair]


def write(path, rows):
    with open(path, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0]))
        w.writeheader()
        w.writerows(rows)
    return str(path)


def event(day, station="T1", **values):
    row = {"event_id": f"{station}_{day}", "station_id": station, "sample_date": day,
           "year": day[:4], **dict.fromkeys(MEASURED, "")}
    row.update(values)
    return row


def rain(row, r7="1", r30="2", r90="3", complete90="1"):
    return dict(row, rainfall_7d=r7, rainfall_30d=r30, rainfall_90d=r90,
                complete_7d="1", complete_30d="1", complete_90d=complete90)


@pytest.fixture
def files(tmp_path):
    stations = write(tmp_path / "stations.csv", [{
        "station_id": "T1", "station_name": "fixture", "latitude": "23.0",
        "longitude": "77.0", "district": "D", "state": "S", "n_events": "2"}])

    def build(events, rain_rows=None, *extra):
        args = ["--stations", stations, "--events", write(tmp_path / "e.csv", events),
                "--report-dir", str(tmp_path / "report")]
        if rain_rows:
            args += ["--rain", write(tmp_path / "r.csv", rain_rows)]
        return args + list(extra)
    build.report = tmp_path / "report"
    return build


@pytest.fixture
def db(monkeypatch):
    url = os.environ.get("DATABASE_URL")
    if not url:
        pytest.skip("DATABASE_URL is not set")
    name = "t_" + uuid.uuid4().hex
    with psycopg.connect(url, autocommit=True) as con:
        con.execute(f"CREATE SCHEMA {name}")
        try:
            con.execute(f"SET search_path TO {name}")
            con.execute((ROOT / "db" / "schema.sql").read_text(encoding="utf-8"))
            monkeypatch.setenv("DATABASE_URL", make_conninfo(url, options=f"-c search_path={name}"))
            yield con
        finally:
            con.rollback()
            con.execute(f"DROP SCHEMA {name} CASCADE")


def issues(files):
    with open(files.report / "issues.csv", encoding="utf-8") as f:
        return {(r["key"], r["rule"], r["column"]) for r in csv.DictReader(f)}


GOOD = [event("2020-01-05", ph="7.5", ec_uScm="300"), event("2020-02-05", do_mgL="6")]


def test_load_twice_gives_same_rows_and_never_fills(db, files):
    args = files(GOOD, [rain(r) for r in GOOD])
    assert main(args) == 0
    q = ("SELECT sample_id, sample_date::text, stat, temp_c, ph, ec_us_cm, do_mg_l, source "
         "FROM sample ORDER BY sample_date")
    first = db.execute(q).fetchall()
    assert main(args) == 0
    assert db.execute(q).fetchall() == first
    assert [r[1:] for r in first] == [
        ("2020-01-05", "inst", None, 7.5, 300.0, None, "cpcb_event"),
        ("2020-02-05", "inst", None, None, None, 6.0, "cpcb_event")]
    assert db.execute("SELECT rain_7d, rain_30d, rain_90d FROM sample_context").fetchall() == [
        (1.0, 2.0, 3.0)] * 2


def test_without_rain_file_context_stays_empty(db, files):
    assert main(files(GOOD)) == 0
    assert db.execute("SELECT count(*) FROM sample_context").fetchone() == (0,)


def test_duplicates_stop_the_load_and_list_every_row(db, files):
    rows = [event("2020-01-05", ph="7"), event("2020-01-05", ph="8")]
    rows[1]["event_id"] += "_b"
    assert main(files(rows)) == 2
    with open(files.report / "duplicates.csv", encoding="utf-8") as f:
        assert sorted(r["ph"] for r in csv.DictReader(f)) == ["7", "8"]
    assert db.execute("SELECT count(*) FROM station").fetchone() == (0,)


def test_duplicate_hidden_by_date_spelling_is_caught(files):
    rows = [event("2020-01-05"), event("20200105")]
    assert main(files(rows, None, "--dry-run")) == 2


def test_each_rule_is_logged(files):
    rows = [event("2020-01-05", ph="15", ec_uScm="BDL", bod_mgL="-1"),
            event("2020-02-05", station="ZZ"), event("05/03/2020")]
    assert main(files(rows, None, "--dry-run")) == 0
    found = issues(files)
    assert ("T1_2020-01-05", "RANGE_PH", "ph") in found
    assert ("T1_2020-01-05", "NOT_NUMERIC", "ec_us_cm") in found
    assert ("T1_2020-01-05", "RANGE_BOD_MG_L", "bod_mg_l") in found
    assert ("ZZ_2020-02-05", "UNKNOWN_STATION", "station_id") in found
    assert ("T1_05/03/2020", "BAD_DATE", "sample_date") in found


def test_bad_rain_windows_are_blanked(db, files):
    rows = [rain(GOOD[0], complete90="0"), rain(GOOD[1], r7="9", r30="2")]
    assert main(files(GOOD, rows)) == 0
    assert db.execute("SELECT rain_7d, rain_30d, rain_90d FROM sample_context").fetchall() == [
        (1.0, 2.0, None)]
    rules = {rule for _, rule, _ in issues(files)}
    assert {"RAIN_WINDOW_INCOMPLETE", "RAIN_WINDOWS_DECREASE"} <= rules


def test_conflicting_event_files_stop_the_load(files, capsys):
    other = [rain(dict(GOOD[0], ph="9.9")), rain(GOOD[1])]
    assert main(files(GOOD, other, "--dry-run")) == 1
    assert "conflicting" in capsys.readouterr().out


def test_extra_row_in_one_file_is_kept(db, files):
    extra = event("2020-03-05", ph="7")
    assert main(files(GOOD, [rain(r) for r in GOOD + [extra]])) == 0
    assert db.execute("SELECT count(*) FROM sample").fetchone() == (3,)


def test_add_sample_context_is_safe_to_rerun(db):
    sql = (ROOT / "db" / "add_sample_context.sql").read_text(encoding="utf-8")
    db.execute(sql)
    db.execute(sql)


# ---------- NWMP (table layout copied from the physicochemical PDF header) ----------

def nwmp_table(*rows):
    names = ["Temperature(\n°C)", "Dissolved \nOxygen \n(mg/L)", "pH", "BOD (mg/L)",
             "Conductivity\n(µmho/cm)", "Turbidity (mg/L)", "Total Dissolved \nSolids (mg/L)"]
    group = ["", "", "", "", "Name Of ", "", "", "", ""]
    sub = ["STN Code", "Monitoring Location", "Latitude", "Longitude", "WaterBody",
           "River Basin", "Sub Basin", "District", "State Name"]
    for name in names:
        group += [name, None]
        sub += ["Min", "Max"]
    return [[group, sub, *rows]]


def nwmp_row(code="1", lat="23.5", values=("20", "30", "5", "8", "7", "8", "1", "2",
                                           "100", "200", "3", "4", "50", "90")):
    return [code, "RIVER X AT \nY", lat, "77.5", "X", "TUNGABHADR\nA", "X",
            "WEST \nZ", "MADHYA \nPRADESH", *values]


def test_nwmp_min_and_max_are_separate_rows():
    log = IssueLog()
    stations, samples = nwmp.parse_tables(nwmp_table(nwmp_row()), "nwmp2024_physico", log)
    station = stations["NWMP-1"]
    assert (station["basin"], station["district"], station["state"]) == (
        "TUNGABHADRA", "WEST Z", "Madhya Pradesh")
    assert [(s["stat"], s["temp_c"], s["ec_us_cm"], s["sample_date"]) for s in samples] == [
        ("min", 20.0, 100.0, None), ("max", 30.0, 200.0, None)]
    assert all(s["turbidity_ntu"] is None and s["nitrate_mg_l"] is None for s in samples)
    _, confirmed = nwmp.parse_tables(nwmp_table(nwmp_row()), "nwmp2024_physico", log, True)
    assert [s["turbidity_ntu"] for s in confirmed] == [3.0, 4.0]


def test_nwmp_bad_values_are_logged():
    log = IssueLog()
    values = ("30", "20") + ("",) * 4 + ("1", "2") + ("",) * 6
    stations, samples = nwmp.parse_tables(
        nwmp_table(nwmp_row(lat="0", values=values)), "nwmp2024_physico", log)
    assert stations["NWMP-1"]["lat"] is None and stations["NWMP-1"]["lon"] is None
    assert all(s["temp_c"] is None and s["bod_mg_l"] is not None for s in samples)
    rules = {e[3] for e in log.entries}
    assert {"MIN_GREATER_THAN_MAX", "COORD_ZERO_PLACEHOLDER"} <= rules


def test_nwmp_changed_header_or_text_file_is_refused():
    table = nwmp_table(nwmp_row())
    table[0][0][13] = "Something else"
    with pytest.raises(ValueError, match="found 0 times"):
        nwmp.parse_tables(table, "nwmp2024_physico", IssueLog())
    with pytest.raises(ValueError, match="original PDF"):
        nwmp.read_pdf_tables("nitrogen.pdf.txt")


def test_nwmp_station_on_a_cpcb_station_is_flagged_not_merged():
    log = IssueLog()
    cpcb = {"T1": {"lat": 23.0, "lon": 77.0}}
    others = {"NWMP-1": {"lat": 23.0002, "lon": 77.0}, "NWMP-2": {"lat": 23.01, "lon": 77.0}}
    flag_same_location(cpcb, others, log)
    assert [e[2] for e in log.entries] == ["NWMP-1"]
    assert set(others) == {"NWMP-1", "NWMP-2"}
