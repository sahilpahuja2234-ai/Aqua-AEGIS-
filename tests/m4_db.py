"""Database fixture for Member 4's tests, built like tests/conftest.py.

Needs DATABASE_URL (skipped without it). Each test gets a throwaway schema
built from db/schema.sql (plus Member 4's proposed hardware_test table,
docs/member4/hardware_test_table.sql, when that file exists), which is
dropped afterwards; your real tables are never touched. DATABASE_URL is
pointed at the throwaway schema for the test, and the fixture yields that
URL.
"""

from __future__ import annotations

import os
import uuid
from pathlib import Path

import pytest

ROOT = Path(__file__).parents[1]
SCHEMA = ROOT / "db" / "schema.sql"
HARDWARE_TEST = ROOT / "docs" / "member4" / "hardware_test_table.sql"


@pytest.fixture
def m4_db(monkeypatch):
    url = os.environ.get("DATABASE_URL")
    if not url:
        pytest.skip("DATABASE_URL is not set")
    import psycopg
    from psycopg.conninfo import make_conninfo

    name = "t_m4_" + uuid.uuid4().hex
    with psycopg.connect(url, autocommit=True) as con:
        con.execute(f"CREATE SCHEMA {name}")
        try:
            con.execute(f"SET search_path TO {name}")
            con.execute(SCHEMA.read_text(encoding="utf-8"))
            if HARDWARE_TEST.exists():
                con.execute(HARDWARE_TEST.read_text(encoding="utf-8"))
            test_url = make_conninfo(url, options=f"-c search_path={name}")
            monkeypatch.setenv("DATABASE_URL", test_url)
            yield test_url
        finally:
            con.execute(f"DROP SCHEMA {name} CASCADE")
