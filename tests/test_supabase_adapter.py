"""
Supabase Postgres Adapter & Migration SQL Verification Tests.
"""

from pathlib import Path

from finsphere.database import db
from finsphere.database import supabase_sync


def test_sql_translation_for_postgres():
    # ? placeholders outside quotes -> %s; ? inside string literals untouched
    q1 = "SELECT * FROM transactions WHERE account_id = ? AND description = 'Why?''s that?'"
    t1 = db.translate_sql_to_postgres(q1)
    assert t1 == "SELECT * FROM transactions WHERE account_id = %s AND description = 'Why?''s that?'"

    # INSERT OR IGNORE -> INSERT ... ON CONFLICT DO NOTHING
    q2 = "INSERT OR IGNORE INTO ai_alerts (id, account_id) VALUES (?, ?)"
    t2 = db.translate_sql_to_postgres(q2)
    assert t2 == "INSERT INTO ai_alerts (id, account_id) VALUES (%s, %s) ON CONFLICT DO NOTHING"

    # MAX(0, ...) -> GREATEST(0, ...)
    q3 = "SELECT MAX(0, COALESCE(-SUM(amount), 0)) AS spent_amount FROM transactions WHERE account_id = ?"
    t3 = db.translate_sql_to_postgres(q3)
    assert "GREATEST(0," in t3
    assert t3.endswith("%s")


def test_supabase_migration_sql_rls_and_security_rules():
    sql_path = Path(db.MIGRATION_SQL_PATH)
    stage1_path = Path(db.STAGE1_MIGRATION_SQL_PATH)
    assert sql_path.exists()
    assert stage1_path.exists()
    sql = sql_path.read_text(encoding="utf-8") + "\n" + stage1_path.read_text(encoding="utf-8")

    expected_tables = [
        "accounts",
        "transactions",
        "budgets",
        "savings_goals",
        "family_approvals",
        "category_limits",
        "profiles",
        "business_invoices",
        "business_inventory",
        "ai_alerts",
        "audit_log",
        "idempotency_keys",
        "learned_rules",
        "payments",
        "upi_payments",
        "csv_import_batches",
        "app_users",
        "family_links",
        "payment_attempts",
        "feed_events",
        "notifications",
    ]
    for tbl in expected_tables:
        assert f"CREATE TABLE IF NOT EXISTS public.{tbl}" in sql
        assert f"ALTER TABLE public.{tbl} ENABLE ROW LEVEL SECURITY;" in sql

    assert "REVOKE ALL ON ALL TABLES IN SCHEMA public FROM anon, authenticated;" in sql
    assert "CREATE OR REPLACE VIEW public.ledger_check" in sql
    assert "security_invoker = true" in sql
    assert "SET search_path = ''" in sql
    assert "finsphere_audit_log_immutable" in sql
    assert "finsphere_transactions_immutable" in sql
    assert "balance BIGINT NOT NULL" in sql
    assert "amount BIGINT NOT NULL" in sql


def test_backend_detection_and_sslmode(monkeypatch, tmp_path):
    # Under temp_db fixture, FINSPHERE_DB_PATH / _OVERRIDE_DB_PATH takes precedence
    assert db.is_postgres() is False
    assert db.get_backend_info()["backend"] == "sqlite"

    # Simulate non-test environment with Supabase URL
    monkeypatch.setattr(db, "_OVERRIDE_DB_PATH", None)
    monkeypatch.delenv("FINSPHERE_DB_PATH", raising=False)
    monkeypatch.setenv(
        "DATABASE_URL",
        "postgresql://postgres.projref:secret@aws-0-ap-south-1.pooler.supabase.com:6543/postgres",
    )
    resolved = db.get_database_url()
    assert resolved is not None
    assert "sslmode=require" in resolved
    info = db.get_backend_info()
    assert info["backend"] == "supabase_postgres"
    assert info["target"] == "aws-0-ap-south-1.pooler.supabase.com"


def test_supabase_rest_sync_payload_and_placeholder_guard(monkeypatch):
    monkeypatch.setenv("SUPABASE_URL", "https://projref.supabase.co")
    monkeypatch.setenv("SUPABASE_KEY", "[YOUR-SECRET-OR-SERVICE-ROLE-KEY]")
    assert supabase_sync.is_supabase_rest_configured() is False

    monkeypatch.setenv("SUPABASE_KEY", "sb_secret_test_key")
    assert supabase_sync.is_supabase_rest_configured() is True

    posted_tables = []

    class FakeResp:
        def __init__(self, status_code=201):
            self.status_code = status_code
            self.text = ""

    def fake_post(url, headers=None, json=None, timeout=None):
        table_name = url.split("/rest/v1/")[1].split("?")[0]
        posted_tables.append((table_name, headers.get("Prefer"), len(json)))
        return FakeResp(201)

    monkeypatch.setattr(supabase_sync.requests, "post", fake_post)
    res = supabase_sync.sync_to_supabase()
    assert res["ok"] is True
    assert any(t == "accounts" and n == 4 for t, _, n in posted_tables)
    assert any(t == "audit_log" and "ignore-duplicates" in p for t, p, _ in posted_tables)
