"""
Pytest fixtures for FinSphere AI.
Prefers an isolated throwaway Postgres schema when TEST_DATABASE_URL / DATABASE_URL
is configured and reachable (never touching public); falls back to isolated tmp_path
SQLite DBs when outbound Postgres TCP port 5432 is blocked/unconfigured locally.
"""

from urllib.parse import urlparse
import os
import socket
import sys
from pathlib import Path
import uuid
import pytest

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from finsphere.database import db  # noqa: E402
from finsphere.modules.auth import (  # noqa: E402
    DEFAULT_PARENT_PIN,
    authenticate_profile,
    set_active_actor,
    set_active_auth,
)


def _reachable_postgres_dsn() -> str | None:
    dsn = (os.environ.get("TEST_DATABASE_URL") or os.environ.get("DATABASE_URL") or "").strip()
    if not dsn:
        return None
    parsed = urlparse(dsn)
    if not parsed.hostname:
        return None
    try:
        with socket.create_connection((parsed.hostname, parsed.port or 5432), timeout=2):
            return dsn
    except OSError:
        return None


@pytest.fixture(autouse=True)
def temp_db(tmp_path, monkeypatch):
    pg_dsn = _reachable_postgres_dsn()
    if pg_dsn:
        schema_name = f"test_fs_{uuid.uuid4().hex[:12]}"
        monkeypatch.setenv("DATABASE_URL", pg_dsn)
        monkeypatch.delenv("FINSPHERE_DB_PATH", raising=False)
        db.set_db_path(None)
        db.set_pg_test_schema(schema_name)

        pool = db._get_pg_pool(pg_dsn)
        with pool.connection() as raw_conn:
            raw_conn.execute(f'CREATE SCHEMA "{schema_name}";')
        db.init_db(force_recreate=False)
        set_active_actor(None)
        authenticate_profile("parent", DEFAULT_PARENT_PIN)
        try:
            yield schema_name
        finally:
            set_active_actor(None)
            set_active_auth(None)
            db.set_pg_test_schema(None)
            with pool.connection() as raw_conn:
                raw_conn.execute(f'DROP SCHEMA IF EXISTS "{schema_name}" CASCADE;')
        return

    test_db_file = str(tmp_path / "test_finsphere.db")
    monkeypatch.setenv("FINSPHERE_DB_PATH", test_db_file)
    db.set_pg_test_schema(None)
    db.set_db_path(test_db_file)
    db.init_db(force_recreate=True, db_path=test_db_file)
    assert db.get_db_path() == test_db_file
    set_active_actor(None)
    authenticate_profile("parent", DEFAULT_PARENT_PIN)
    yield test_db_file
    set_active_actor(None)
    set_active_auth(None)
    db.set_db_path(None)
