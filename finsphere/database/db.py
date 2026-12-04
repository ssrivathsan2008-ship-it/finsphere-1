"""
FinSphere AI - Database Management Layer
Handles SQLite initialization, atomic BEGIN IMMEDIATE transactions,
schema versioning, idempotency records, and append-only audit logging.
All monetary columns are stored as INTEGER paise (1 INR = 100 paise).
"""

import json
import os
import sqlite3
import uuid
from contextlib import contextmanager
from datetime import datetime
from typing import Any, Dict, Generator, List, Optional

DB_DIR = os.path.join(os.path.dirname(os.path.dirname(__file__)), "data")
DB_PATH = os.path.join(DB_DIR, "finsphere.db")
SCHEMA_VERSION = 5

_OVERRIDE_DB_PATH: Optional[str] = None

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


def get_db_path() -> str:
    """Resolve active SQLite database path and ensure its parent directory exists."""
    path = _OVERRIDE_DB_PATH or os.environ.get("FINSPHERE_DB_PATH") or DB_PATH
    parent = os.path.dirname(os.path.abspath(path))
    if parent:
        os.makedirs(parent, exist_ok=True)
    return path


@contextmanager
def transaction() -> Generator[sqlite3.Connection, None, None]:
    """
    Atomic write transaction context manager:
    opens a single connection, executes BEGIN IMMEDIATE, commits on clean exit,
    and rolls back on any exception.
    """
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
def get_db_connection() -> Generator[sqlite3.Connection, None, None]:
    """Read/write connection context manager backed by an immediate transaction."""
    with transaction() as conn:
        yield conn


def log_audit(
    conn: sqlite3.Connection,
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
    conn: sqlite3.Connection,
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
    conn: sqlite3.Connection,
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
    """Detect legacy pre-paise schema (user_version < SCHEMA_VERSION) on existing DB files."""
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


def init_db(force_recreate: bool = False, db_path: Optional[str] = None) -> None:
    """Initialize SQLite tables and populate seed data if empty."""
    if db_path is not None:
        set_db_path(db_path)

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
