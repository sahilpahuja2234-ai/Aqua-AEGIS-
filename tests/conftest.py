"""Fixtures for the ingestion and simulator tests. All values are made-up fixtures.

Needs DATABASE_URL (skipped without it). Each test gets a throwaway schema built from
db/schema.sql, which is dropped afterwards; your real tables are never touched.
"""
import os
import uuid
from pathlib import Path

import psycopg
import pytest
from fastapi.testclient import TestClient
from psycopg.conninfo import make_conninfo

from ingest.app import app
from dotenv import load_dotenv

load_dotenv(override=True)
ROOT = Path(__file__).parents[1]
KEY = "test-key-not-a-secret"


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
            monkeypatch.setenv("NODE01_KEY", KEY)
            yield con
        finally:
            con.execute(f"DROP SCHEMA {name} CASCADE")


@pytest.fixture
def client(db):
    return TestClient(app)
