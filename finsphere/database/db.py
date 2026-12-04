"""
FinSphere AI - Database Management Layer
Supports dual backends:
1. Supabase Postgres (when SUPABASE_DB_URL or DATABASE_URL is configured via env or .streamlit/secrets.toml)
2. Local SQLite in WAL mode (default fallback and isolated pytest fixture mode)

All monetary columns are stored as integer paise (1 INR = 100 paise).
"""

from contextlib import contextmanager
from datetime import datetime
import json
import os
import re
import sqlite3
import tomllib
from typing import Any, Dict, Generator, List, Optional, Sequence
from urllib.parse import urlparse
import uuid

DB_DIR = os.path.join(os.path.dirname(os.path.dirname(__file__)), "data")
DB_PATH = os.path.join(DB_DIR, "finsphere.db")
MIGRATION_SQL_PATH = os.path.join(
    os.path.dirname(os.path.dirname(os.path.dirname(__file__))),
    "supabase",
    "migrations",
    "20261204000001_init_finsphere.sql",
)
SECRETS_PATH = os.path.join(
    os.path.dirname(os.path.dirname(os.path.dirname(__file__))),
    ".streamlit",
    "secrets.toml",
)
SCHEMA_VERSION = 5

_OVERRIDE_DB_PATH: Optional[str] = None
_PG_POOL: Any = None
_PG_POOL_DSN: Optional[str] = None

DatabaseError = sqlite3.DatabaseError

SCHEMA_SQL = """
PRAGMA journal_mode=WAL;
PRAGMA foreign_keys=ON;

CREATE TABLE IF NOT EXISTS accounts (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    account_type TEXT NOT NULL, -- 'personal', 'family_parent', 'family_teen', 'business'
    balance INTEGER NOT NULL DEFAULT 0,
    currency TEXT NOT NULL DEFAULT 'INR',
    monthly_allowance INTEGER NOT NULL DEFAULT 0,
    spending_limit INTEGER NOT NULL DEFAULT 0,
    daily_limit INTEGER NOT NULL DEFAULT 0,
    monthly_limit INTEGER NOT NULL DEFAULT 0,
    last_disbursed_month TEXT DEFAULT NULL,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS transactions (
    id TEXT PRIMARY KEY,
    account_id TEXT NOT NULL,
    date TEXT NOT NULL,
    description TEXT NOT NULL,
    amount INTEGER NOT NULL, -- Paise: positive = credit, negative = debit
    category TEXT NOT NULL,
    type TEXT NOT NULL, -- 'income', 'expense', 'transfer', 'opening', 'reversal'
    status TEXT NOT NULL DEFAULT 'completed', -- 'completed', 'pending_approval', 'rejected', 'flagged'
    counterparty TEXT DEFAULT '',
    merchant TEXT DEFAULT '',
    payment_method TEXT DEFAULT 'UPI',
    is_suspicious INTEGER DEFAULT 0,
    is_duplicate INTEGER DEFAULT 0,
    approval_id TEXT DEFAULT NULL,
    payment_id TEXT DEFAULT NULL,
    idempotency_key TEXT UNIQUE DEFAULT NULL,
    reversal_of TEXT DEFAULT NULL,
    created_at TEXT NOT NULL,
    FOREIGN KEY(account_id) REFERENCES accounts(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS budgets (
    id TEXT PRIMARY KEY,
    account_id TEXT NOT NULL,
    category TEXT NOT NULL,
    month_year TEXT NOT NULL, -- 'YYYY-MM'
    allocated_amount INTEGER NOT NULL,
    spent_amount INTEGER NOT NULL DEFAULT 0,
    FOREIGN KEY(account_id) REFERENCES accounts(id) ON DELETE CASCADE,
    UNIQUE(account_id, category, month_year)
);

CREATE TABLE IF NOT EXISTS savings_goals (
    id TEXT PRIMARY KEY,
    account_id TEXT NOT NULL,
    title TEXT NOT NULL,
    target_amount INTEGER NOT NULL,
    current_amount INTEGER NOT NULL DEFAULT 0,
    target_date TEXT NOT NULL,
    category TEXT DEFAULT 'General',
    status TEXT DEFAULT 'active',
    FOREIGN KEY(account_id) REFERENCES accounts(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS family_approvals (
    id TEXT PRIMARY KEY,
    teen_account_id TEXT NOT NULL,
    parent_account_id TEXT NOT NULL,
    amount INTEGER NOT NULL,
    description TEXT NOT NULL,
    merchant TEXT DEFAULT '',
    category TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'pending', -- 'pending', 'approved', 'rejected', 'expired'
    requested_at TEXT NOT NULL,
    expires_at TEXT DEFAULT NULL,
    reviewed_at TEXT,
    parent_notes TEXT DEFAULT '',
    limit_reason TEXT DEFAULT '',
    linked_tx_id TEXT DEFAULT NULL,
    FOREIGN KEY(teen_account_id) REFERENCES accounts(id) ON DELETE CASCADE,
    FOREIGN KEY(parent_account_id) REFERENCES accounts(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS category_limits (
    id TEXT PRIMARY KEY,
    account_id TEXT NOT NULL,
    category TEXT NOT NULL,
    monthly_cap INTEGER NOT NULL,
    updated_at TEXT NOT NULL,
    FOREIGN KEY(account_id) REFERENCES accounts(id) ON DELETE CASCADE,
    UNIQUE(account_id, category)
);

CREATE TABLE IF NOT EXISTS profiles (
    id TEXT PRIMARY KEY,
    account_id TEXT NOT NULL,
    role TEXT NOT NULL UNIQUE, -- 'parent', 'teen'
    display_name TEXT NOT NULL,
    pin_hash TEXT NOT NULL,
    pin_salt TEXT NOT NULL,
    created_at TEXT NOT NULL,
    FOREIGN KEY(account_id) REFERENCES accounts(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS business_invoices (
    id TEXT PRIMARY KEY,
    account_id TEXT NOT NULL,
    invoice_number TEXT NOT NULL,
    client_name TEXT NOT NULL,
    amount INTEGER NOT NULL,
    due_date TEXT NOT NULL,
    issue_date TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'pending', -- 'paid', 'pending', 'overdue'
    type TEXT NOT NULL DEFAULT 'receivable', -- 'receivable', 'payable'
    description TEXT DEFAULT '',
    FOREIGN KEY(account_id) REFERENCES accounts(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS business_inventory (
    id TEXT PRIMARY KEY,
    account_id TEXT NOT NULL,
    item_name TEXT NOT NULL,
    category TEXT NOT NULL,
    quantity INTEGER NOT NULL DEFAULT 0,
    unit_cost INTEGER NOT NULL DEFAULT 0,
    reorder_level INTEGER NOT NULL DEFAULT 10,
    last_restocked TEXT NOT NULL,
    FOREIGN KEY(account_id) REFERENCES accounts(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS ai_alerts (
    id TEXT PRIMARY KEY,
    account_id TEXT NOT NULL,
    alert_type TEXT NOT NULL, -- 'duplicate', 'suspicious_activity', 'budget_overrun', 'cash_flow_warning', 'saving_tip'
    severity TEXT NOT NULL DEFAULT 'medium', -- 'low', 'medium', 'high', 'critical'
    title TEXT NOT NULL,
    message TEXT NOT NULL,
    related_id TEXT DEFAULT '',
    created_at TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'active', -- 'active', 'dismissed', 'resolved'
    FOREIGN KEY(account_id) REFERENCES accounts(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS audit_log (
    id TEXT PRIMARY KEY,
    ts TEXT NOT NULL,
    actor TEXT NOT NULL,
    action TEXT NOT NULL,
    entity TEXT NOT NULL,
    entity_id TEXT NOT NULL,
    details_json TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS idempotency_keys (
    key TEXT PRIMARY KEY,
    operation TEXT NOT NULL,
    result_json TEXT NOT NULL,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS learned_rules (
    id TEXT PRIMARY KEY,
    pattern TEXT NOT NULL UNIQUE,
    category TEXT NOT NULL,
    match_type TEXT NOT NULL DEFAULT 'keyword',
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS payments (
    id TEXT PRIMARY KEY,
    account_id TEXT NOT NULL,
    tx_id TEXT UNIQUE DEFAULT NULL,
    amount INTEGER NOT NULL,
    description TEXT NOT NULL,
    category TEXT NOT NULL DEFAULT 'Operations',
    merchant TEXT DEFAULT '',
    payment_method TEXT DEFAULT 'UPI',
    status TEXT NOT NULL DEFAULT 'initiated', -- 'initiated', 'pending', 'completed', 'failed', 'reversed'
    failure_mode TEXT DEFAULT NULL,
    error_message TEXT DEFAULT '',
    attempt_count INTEGER NOT NULL DEFAULT 0,
    max_attempts INTEGER NOT NULL DEFAULT 3,
    next_retry_at TEXT DEFAULT NULL,
    idempotency_key TEXT UNIQUE DEFAULT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    FOREIGN KEY(account_id) REFERENCES accounts(id) ON DELETE CASCADE
);

-- Enforce append-only semantics on audit_log
CREATE TRIGGER IF NOT EXISTS trg_audit_no_update
BEFORE UPDATE ON audit_log
BEGIN
    SELECT RAISE(ABORT, 'audit_log is append-only');
END;

CREATE TRIGGER IF NOT EXISTS trg_audit_no_delete
BEFORE DELETE ON audit_log
BEGIN
    SELECT RAISE(ABORT, 'audit_log is append-only');
END;

-- Performance indices
CREATE INDEX IF NOT EXISTS idx_trans_account_date ON transactions(account_id, date);
CREATE INDEX IF NOT EXISTS idx_trans_category ON transactions(category);
CREATE INDEX IF NOT EXISTS idx_trans_approval ON transactions(approval_id);
CREATE INDEX IF NOT EXISTS idx_budgets_account_month ON budgets(account_id, month_year);
CREATE INDEX IF NOT EXISTS idx_invoices_account_status ON business_invoices(account_id, status);
CREATE INDEX IF NOT EXISTS idx_alerts_account_status ON ai_alerts(account_id, status);
CREATE UNIQUE INDEX IF NOT EXISTS idx_alerts_dedupe ON ai_alerts(account_id, alert_type, related_id) WHERE related_id != '';
CREATE INDEX IF NOT EXISTS idx_audit_entity ON audit_log(entity, entity_id);
CREATE INDEX IF NOT EXISTS idx_audit_ts ON audit_log(ts);
CREATE INDEX IF NOT EXISTS idx_payments_status ON payments(status, next_retry_at);
"""


def set_db_path(path: Optional[str]) -> None:
    """Override the SQLite database path (primarily for isolated tests)."""
    global _OVERRIDE_DB_PATH
    _OVERRIDE_DB_PATH = path


def _read_secrets_database_url() -> Optional[str]:
    if not os.path.exists(SECRETS_PATH):
        return None
    try:
        with open(SECRETS_PATH, "rb") as fh:
            data = tomllib.load(fh)
        for key in ("SUPABASE_DB_URL", "DATABASE_URL"):
            val = data.get(key)
            if isinstance(val, str) and val.strip():
                return val.strip()
        pg_section = data.get("postgres") or data.get("supabase")
        if isinstance(pg_section, dict):
            for key in ("db_url", "database_url", "url"):
                val = pg_section.get(key)
                if isinstance(val, str) and val.strip() and val.strip().startswith("postgres"):
                    return val.strip()
    except Exception:
        return None
    return None


def get_database_url() -> Optional[str]:
    """
    Resolve Supabase Postgres DSN if configured and not overridden by a SQLite test path.
    """
    if _OVERRIDE_DB_PATH or os.environ.get("FINSPHERE_DB_PATH"):
        return None
    dsn = (os.environ.get("SUPABASE_DB_URL") or os.environ.get("DATABASE_URL") or "").strip()
    if not dsn:
        dsn = _read_secrets_database_url() or ""
    if not dsn or "[YOUR-" in dsn or "[DB-PASSWORD]" in dsn:
        return None
    if ("supabase.co" in dsn or "supabase.com" in dsn) and "sslmode=" not in dsn:
        sep = "&" if "?" in dsn else "?"
        dsn = f"{dsn}{sep}sslmode=require"
    return dsn


def is_postgres() -> bool:
    return bool(get_database_url())


def get_backend_info() -> Dict[str, str]:
    dsn = get_database_url()
    if dsn:
        parsed = urlparse(dsn)
        host = parsed.hostname or "supabase"
        return {
            "backend": "supabase_postgres",
            "label": "Supabase Postgres",
            "target": host,
        }
    return {
        "backend": "sqlite",
        "label": "Local SQLite",
        "target": get_db_path(),
    }


def get_db_path() -> str:
    """Resolve active SQLite database path and ensure its parent directory exists."""
    path = _OVERRIDE_DB_PATH or os.environ.get("FINSPHERE_DB_PATH") or DB_PATH
    parent = os.path.dirname(os.path.abspath(path))
    if parent:
        os.makedirs(parent, exist_ok=True)
    return path


def translate_sql_to_postgres(query: str) -> str:
    """
    Translate FinSphere SQLite-style queries (? placeholders, INSERT OR IGNORE, MAX(0, ...))
    into PostgreSQL-compatible SQL while preserving ? inside single-quoted string literals.
    """
    sql = query.strip()
    insert_or_ignore = bool(re.match(r"^\s*INSERT\s+OR\s+IGNORE\s+INTO\b", sql, flags=re.IGNORECASE))
    if insert_or_ignore:
        sql = re.sub(r"^\s*INSERT\s+OR\s+IGNORE\s+INTO\b", "INSERT INTO", sql, count=1, flags=re.IGNORECASE)

    sql = re.sub(r"\bMAX\s*\(\s*0\s*,", "GREATEST(0,", sql, flags=re.IGNORECASE)

    out: List[str] = []
    in_single = False
    i = 0
    n = len(sql)
    while i < n:
        ch = sql[i]
        if ch == "'":
            out.append(ch)
            if in_single and i + 1 < n and sql[i + 1] == "'":
                out.append("'")
                i += 2
                continue
            in_single = not in_single
        elif ch == "?" and not in_single:
            out.append("%s")
        else:
            out.append(ch)
        i += 1
    translated = "".join(out)

    if insert_or_ignore and "ON CONFLICT" not in translated.upper():
        if translated.endswith(";"):
            translated = translated[:-1] + " ON CONFLICT DO NOTHING;"
        else:
            translated = translated + " ON CONFLICT DO NOTHING"
    return translated


class _PgCompatCursor:
    def __init__(self, cur: Any):
        self._cur = cur

    @property
    def rowcount(self) -> int:
        return int(self._cur.rowcount)

    def fetchone(self) -> Optional[Dict[str, Any]]:
        return self._cur.fetchone()

    def fetchall(self) -> List[Dict[str, Any]]:
        return list(self._cur.fetchall())


class _PgCompatConnection:
    """Thin adapter exposing sqlite3-like execute/executemany/cursor on a psycopg connection."""

    def __init__(self, raw_conn: Any):
        self._conn = raw_conn

    def cursor(self) -> "_PgCompatConnection":
        return self

    def execute(self, query: str, params: Sequence[Any] = ()) -> _PgCompatCursor:
        pg_sql = translate_sql_to_postgres(query)
        cur = self._conn.execute(pg_sql, tuple(params) if params else None)
        return _PgCompatCursor(cur)

    def executemany(self, query: str, params_seq: Sequence[Sequence[Any]]) -> None:
        pg_sql = translate_sql_to_postgres(query)
        with self._conn.cursor() as cur:
            cur.executemany(pg_sql, [tuple(p) for p in params_seq])


def _get_pg_pool(dsn: str) -> Any:
    global _PG_POOL, _PG_POOL_DSN
    if _PG_POOL is not None and _PG_POOL_DSN == dsn:
        return _PG_POOL

    try:
        from psycopg.rows import dict_row
        from psycopg_pool import ConnectionPool
    except ImportError as exc:
        raise ImportError(
            "Supabase Postgres requires psycopg[binary] and psycopg-pool. "
            "Install with: python -m pip install 'psycopg[binary]' psycopg-pool"
        ) from exc

    if _PG_POOL is not None:
        try:
            _PG_POOL.close()
        except Exception:
            pass

    _PG_POOL = ConnectionPool(
        conninfo=dsn,
        min_size=1,
        max_size=8,
        timeout=8.0,
        kwargs={
            "row_factory": dict_row,
            "prepare_threshold": None,  # Required for PgBouncer transaction-mode pooling
            "autocommit": True,
            "connect_timeout": 5,
        },
    )
    _PG_POOL_DSN = dsn
    return _PG_POOL


@contextmanager
def transaction() -> Generator[Any, None, None]:
    """
    Atomic write transaction context manager:
    - On SQLite: single connection, BEGIN IMMEDIATE, COMMIT/ROLLBACK.
    - On Supabase Postgres: pooled connection, BEGIN ISOLATION LEVEL SERIALIZABLE, COMMIT/ROLLBACK.
    """
    dsn = get_database_url()
    if dsn:
        pool = _get_pg_pool(dsn)
        with pool.connection() as raw_conn:
            raw_conn.execute("BEGIN ISOLATION LEVEL SERIALIZABLE;")
            try:
                yield _PgCompatConnection(raw_conn)
                raw_conn.execute("COMMIT;")
            except Exception:
                raw_conn.execute("ROLLBACK;")
                raise
        return

    conn = sqlite3.connect(get_db_path(), isolation_level=None, timeout=30.0)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys=ON;")
    conn.execute("PRAGMA busy_timeout=30000;")
    conn.execute("BEGIN IMMEDIATE;")
    try:
        yield conn
        conn.execute("COMMIT;")
    except Exception:
        conn.execute("ROLLBACK;")
        raise
    finally:
        conn.close()


@contextmanager
def get_db_connection() -> Generator[Any, None, None]:
    """Read/write connection context manager backed by an atomic transaction."""
    with transaction() as conn:
        yield conn


def log_audit(
    conn: Any,
    actor: str,
    action: str,
    entity: str,
    entity_id: str,
    details: Optional[Dict[str, Any]] = None,
) -> str:
    """Append an immutable audit_log record inside the caller's transaction."""
    audit_id = f"AUD-{uuid.uuid4().hex[:10].upper()}"
    ts = datetime.now().isoformat()
    payload = json.dumps(details or {}, default=str)
    conn.execute(
        """INSERT INTO audit_log (id, ts, actor, action, entity, entity_id, details_json)
           VALUES (?, ?, ?, ?, ?, ?, ?)""",
        (audit_id, ts, actor, action, entity, entity_id, payload),
    )
    return audit_id


def get_idempotent_result(
    conn: Any,
    idempotency_key: Optional[str],
    operation: str,
) -> Optional[Any]:
    """Return previously stored result for idempotency_key if already executed."""
    if not idempotency_key:
        return None
    row = conn.execute(
        "SELECT operation, result_json FROM idempotency_keys WHERE key = ?",
        (idempotency_key,),
    ).fetchone()
    if not row:
        return None
    if row["operation"] != operation:
        raise ValueError(
            f"Idempotency key {idempotency_key!r} already used for operation {row['operation']!r}"
        )
    return json.loads(row["result_json"])


def save_idempotent_result(
    conn: Any,
    idempotency_key: Optional[str],
    operation: str,
    result: Any,
) -> None:
    """Store idempotent operation result inside the caller's transaction."""
    if not idempotency_key:
        return
    conn.execute(
        """INSERT INTO idempotency_keys (key, operation, result_json, created_at)
           VALUES (?, ?, ?, ?)""",
        (idempotency_key, operation, json.dumps(result, default=str), datetime.now().isoformat()),
    )


def _needs_schema_recreate(path: str) -> bool:
    """Detect legacy SQLite schema (user_version < SCHEMA_VERSION) on existing DB files."""
    if not os.path.exists(path) or os.path.getsize(path) == 0:
        return False
    conn = sqlite3.connect(path)
    try:
        version = conn.execute("PRAGMA user_version").fetchone()[0]
        has_accounts = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='accounts'"
        ).fetchone()
        return bool(has_accounts and version < SCHEMA_VERSION)
    finally:
        conn.close()


def _init_postgres(force_recreate: bool = False) -> None:
    dsn = get_database_url()
    if not dsn:
        return
    pool = _get_pg_pool(dsn)
    with pool.connection() as raw_conn:
        exists_row = raw_conn.execute("SELECT to_regclass('public.accounts') AS tbl;").fetchone()
        if not exists_row or exists_row["tbl"] is None:
            with open(MIGRATION_SQL_PATH, "r", encoding="utf-8") as fh:
                migration_sql = fh.read()
            raw_conn.execute("BEGIN;")
            try:
                raw_conn.execute(migration_sql)
                raw_conn.execute("COMMIT;")
            except Exception:
                raw_conn.execute("ROLLBACK;")
                raise
        elif force_recreate:
            raw_conn.execute("BEGIN;")
            try:
                raw_conn.execute("ALTER TABLE public.audit_log DISABLE TRIGGER ALL;")
                raw_conn.execute(
                    """TRUNCATE TABLE
                       public.payments, public.learned_rules, public.idempotency_keys,
                       public.audit_log, public.ai_alerts, public.business_inventory,
                       public.business_invoices, public.profiles, public.category_limits,
                       public.family_approvals, public.savings_goals, public.budgets,
                       public.transactions, public.accounts
                       CASCADE;"""
                )
                raw_conn.execute("ALTER TABLE public.audit_log ENABLE TRIGGER ALL;")
                raw_conn.execute("COMMIT;")
            except Exception:
                raw_conn.execute("ROLLBACK;")
                raise

    with transaction() as conn:
        row = conn.execute("SELECT COUNT(*) AS cnt FROM accounts").fetchone()
        if int(row["cnt"]) == 0:
            from finsphere.database.seed_data import populate_seed_data
            populate_seed_data(conn)


def init_db(force_recreate: bool = False, db_path: Optional[str] = None) -> None:
    """Initialize database tables and populate seed data if empty."""
    if db_path is not None:
        set_db_path(db_path)

    if get_database_url():
        _init_postgres(force_recreate=force_recreate)
        return

    active_path = get_db_path()
    if force_recreate or _needs_schema_recreate(active_path):
        for suffix in ("", "-wal", "-shm"):
            target = f"{active_path}{suffix}"
            if os.path.exists(target):
                try:
                    os.remove(target)
                except OSError:
                    pass

    conn = sqlite3.connect(active_path, isolation_level=None, timeout=30.0)
    conn.row_factory = sqlite3.Row
    try:
        conn.executescript(SCHEMA_SQL)
        conn.execute(f"PRAGMA user_version = {SCHEMA_VERSION};")
    finally:
        conn.close()

    with transaction() as conn:
        count = conn.execute("SELECT COUNT(*) FROM accounts").fetchone()[0]
        if count == 0:
            from finsphere.database.seed_data import populate_seed_data
            populate_seed_data(conn)


def execute_query(query: str, params: tuple = ()) -> List[Dict[str, Any]]:
    """Execute a read-only query and return list of dictionaries."""
    dsn = get_database_url()
    if dsn:
        pool = _get_pg_pool(dsn)
        pg_sql = translate_sql_to_postgres(query)
        with pool.connection() as raw_conn:
            rows = raw_conn.execute(pg_sql, params or None).fetchall()
            return [dict(row) for row in rows]

    conn = sqlite3.connect(get_db_path(), timeout=30.0)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys=ON;")
    conn.execute("PRAGMA busy_timeout=30000;")
    try:
        rows = conn.execute(query, params).fetchall()
        return [dict(row) for row in rows]
    finally:
        conn.close()


def execute_insert(query: str, params: tuple = ()) -> None:
    """Execute a single-statement write inside an atomic transaction."""
    with transaction() as conn:
        conn.execute(query, params)
