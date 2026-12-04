"""
Pytest fixtures for FinSphere AI.
Every test runs against a fresh temporary SQLite database and never touches finsphere.db.
"""

import os
import sys
from pathlib import Path
import pytest

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from finsphere.database import db  # noqa: E402
from finsphere.modules.auth import DEFAULT_PARENT_PIN, authenticate_profile, set_active_auth  # noqa: E402


@pytest.fixture(autouse=True)
def temp_db(tmp_path, monkeypatch):
    test_db_file = str(tmp_path / "test_finsphere.db")
    monkeypatch.setenv("FINSPHERE_DB_PATH", test_db_file)
    db.set_db_path(test_db_file)
    db.init_db(force_recreate=True, db_path=test_db_file)
    assert db.get_db_path() == test_db_file
    authenticate_profile("parent", DEFAULT_PARENT_PIN)
    yield test_db_file
    set_active_auth(None)
    db.set_db_path(None)
