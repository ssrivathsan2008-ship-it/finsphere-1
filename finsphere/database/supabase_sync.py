"""
FinSphere - Supabase HTTPS Data API (PostgREST) Sync Client
Works over HTTPS port 443 when direct Postgres TCP ports (5432/6543) are blocked
by a local network firewall. Uses server-side service_role / secret key only.
"""

import os
import tomllib
from typing import Any, Dict, List, Optional, Tuple
import requests

from finsphere.database.db import SECRETS_PATH, execute_query

SYNC_TABLES_IN_ORDER: List[Tuple[str, str]] = [
    ("accounts", "id"),
    ("app_users", "id"),
    ("family_links", "id"),
    ("profiles", "id"),
    ("category_limits", "id"),
    ("budgets", "id"),
    ("savings_goals", "id"),
    ("transactions", "id"),
    ("family_approvals", "id"),
    ("business_invoices", "id"),
    ("business_inventory", "id"),
    ("ai_alerts", "id"),
    ("notifications", "id"),
    ("learned_rules", "id"),
    ("payments", "id"),
    ("payment_attempts", "id"),
    ("feed_events", "id"),
    ("upi_payments", "id"),
    ("csv_import_batches", "id"),
    ("idempotency_keys", "key"),
    ("audit_log", "id"),
]


def _read_secrets() -> Dict[str, Any]:
    if not os.path.exists(SECRETS_PATH):
        return {}
    try:
        with open(SECRETS_PATH, "rb") as fh:
            return tomllib.load(fh)
    except Exception:
        return {}


def get_supabase_rest_config() -> Optional[Dict[str, str]]:
    """Return {'url': ..., 'key': ...} if SUPABASE_URL and SUPABASE_KEY are configured."""
    secrets = _read_secrets()
    url = (
        os.environ.get("SUPABASE_URL")
        or secrets.get("SUPABASE_URL")
        or ""
    ).strip().rstrip("/")
    key = (
        os.environ.get("SUPABASE_SERVICE_ROLE_KEY")
        or os.environ.get("SUPABASE_KEY")
        or secrets.get("SUPABASE_SERVICE_ROLE_KEY")
        or secrets.get("SUPABASE_KEY")
        or ""
    ).strip()

    if not url or not key or "[YOUR-" in key:
        return None
    return {"url": url, "key": key}


def is_supabase_rest_configured() -> bool:
    return get_supabase_rest_config() is not None


def _headers(api_key: str, prefer: Optional[str] = None) -> Dict[str, str]:
    hdrs = {
        "apikey": api_key,
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json",
    }
    if prefer:
        hdrs["Prefer"] = prefer
    return hdrs


def verify_supabase_rest(timeout: float = 8.0) -> Dict[str, Any]:
    """Verify HTTPS connectivity and table availability on Supabase PostgREST."""
    cfg = get_supabase_rest_config()
    if not cfg:
        return {"ok": False, "error": "SUPABASE_URL or SUPABASE_KEY not configured"}

    endpoint = f"{cfg['url']}/rest/v1/accounts?select=id&limit=1"
    try:
        resp = requests.get(endpoint, headers=_headers(cfg["key"]), timeout=timeout)
        if resp.status_code == 200:
            return {"ok": True, "status": 200, "url": cfg["url"]}
        return {
            "ok": False,
            "status": resp.status_code,
            "error": resp.text[:300],
        }
    except requests.RequestException as exc:
        return {"ok": False, "error": str(exc)}


def sync_to_supabase(timeout: float = 15.0) -> Dict[str, Any]:
    """
    Upsert all local FinSphere SQLite tables to Supabase over HTTPS port 443.
    Note: audit_log rows are inserted with ON CONFLICT DO NOTHING (never updated).
    """
    cfg = get_supabase_rest_config()
    if not cfg:
        raise ValueError("SUPABASE_URL and SUPABASE_KEY must be configured in secrets.toml or env")

    counts: Dict[str, int] = {}
    for table, conflict_col in SYNC_TABLES_IN_ORDER:
        rows = execute_query(f"SELECT * FROM {table}")
        if not rows:
            counts[table] = 0
            continue

        resolution = "ignore-duplicates" if table == "audit_log" else "merge-duplicates"
        endpoint = f"{cfg['url']}/rest/v1/{table}?on_conflict={conflict_col}"
        resp = requests.post(
            endpoint,
            headers=_headers(cfg["key"], prefer=f"resolution={resolution},return=minimal"),
            json=rows,
            timeout=timeout,
        )
        if resp.status_code not in (200, 201, 204):
            raise RuntimeError(
                f"Supabase HTTPS sync failed on table '{table}' ({resp.status_code}): {resp.text[:300]}"
            )
        counts[table] = len(rows)

    return {"ok": True, "url": cfg["url"], "synced_rows": counts}
