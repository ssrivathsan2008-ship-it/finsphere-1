"""
FinSphere AI - Family Finance & Governance Module
Handles Parent-Teenager relationships, scheduled monthly allowance with double-pay guard,
multi-tier limits (per-transaction, daily, monthly, per-category), approval expiry,
and service-layer Parent/Teen role enforcement.
All monetary values are integer paise (1 INR = 100 paise).
"""

from datetime import datetime, timedelta
import sqlite3
from typing import Any, Dict, List, Optional, Tuple, Union
import uuid

from finsphere.database.db import (
    execute_query,
    get_idempotent_result,
    lock_accounts,
    log_audit,
    save_idempotent_result,
    transaction,
)
from finsphere.exceptions import InsufficientFunds, InvalidApprovalState, PermissionDenied
from finsphere.modules.ai_engine import intelligent_categorize
from finsphere.modules.auth import (
    Actor,
    AuthContext,
    actor_audit_str,
    get_accessible_account_ids,
    require_access_to_account,
    require_parent,
    require_role,
    resolve_service_actor,
    verify_parent_pin,
)
from finsphere.modules.pipeline import (
    check_budget_and_alert,
    emit_post_insert_alerts,
    evaluate_pre_insert_flags,
)
from finsphere.money import fmt_inr


def _require_parent_role_and_access(
    auth: Optional[AuthContext],
    actor: Optional[Union[Actor, str]],
    *account_ids: str,
    pin: Optional[str] = None,
    require_pin: bool = False,
) -> Actor:
    """Enforce parent role (rejecting teen/individual/business_owner), optional PIN, and family_links access."""
    if require_pin:
        act = require_parent(auth, actor=actor, pin=pin)
    elif isinstance(actor, Actor):
        act = require_role(actor, "parent", "system")
    elif auth is not None or resolve_service_actor(actor).user_id.startswith("LEGACY-PIN"):
        act = require_parent(auth, actor=actor, pin=pin)
    else:
        act = require_role(resolve_service_actor(actor), "parent", "system")

    for aid in account_ids:
        if aid:
            require_access_to_account(act, aid)
    return act


def get_linked_teens(actor: Optional[Actor] = None) -> List[Dict[str, Any]]:
    """Return teenager accounts accessible to this actor (linked via family_links for parents)."""
    act = resolve_service_actor(actor)
    require_role(act, "parent", "teen", "system")
    if act.role == "system" or act.user_id.startswith("LEGACY-PIN"):
        return execute_query("SELECT * FROM accounts WHERE account_type = 'family_teen' ORDER BY id ASC")
    if act.role == "teen":
        return execute_query(
            "SELECT * FROM accounts WHERE id = ? AND account_type = 'family_teen'",
            (act.primary_account_id,),
        )
    return execute_query(
        """SELECT a.*
           FROM accounts a
           JOIN family_links fl ON fl.teen_account_id = a.id
           WHERE fl.parent_user_id = ?
           ORDER BY a.id ASC""",
        (act.user_id,),
    )


def get_family_accounts(actor: Optional[Actor] = None) -> Dict[str, Any]:
    act = resolve_service_actor(actor)
    require_role(act, "parent", "teen", "system")
    teens = get_linked_teens(act)
    parent_rows: List[Dict[str, Any]] = []
    if act.role == "parent":
        if act.user_id.startswith("LEGACY-PIN"):
            parent_rows = execute_query("SELECT * FROM accounts WHERE account_type = 'family_parent'")
        else:
            parent_rows = execute_query(
                "SELECT * FROM accounts WHERE id = ? AND account_type = 'family_parent'",
                (act.primary_account_id,),
            )
    elif act.role == "system":
        parent_rows = execute_query("SELECT * FROM accounts WHERE account_type = 'family_parent'")
    elif act.role == "teen":
        parent_rows = execute_query(
            """SELECT a.id, a.name, a.account_type
               FROM accounts a
               JOIN family_links fl ON fl.parent_account_id = a.id
               WHERE fl.teen_account_id = ?""",
            (act.primary_account_id,),
        )
    return {
        "parent": parent_rows[0] if parent_rows else None,
        "teen": teens[0] if teens else None,
        "teens": teens,
    }


def get_category_limits(
    account_id: str = "ACC-TEEN-01",
    actor: Optional[Actor] = None,
) -> List[Dict[str, Any]]:
    act = resolve_service_actor(actor)
    require_role(act, "parent", "teen", "system")
    require_access_to_account(act, account_id)
    return execute_query(
        "SELECT * FROM category_limits WHERE account_id = ? ORDER BY category ASC",
        (account_id,),
    )


def _compute_teen_spend_totals(
    conn: sqlite3.Connection,
    teen_account_id: str,
    now_dt: Optional[datetime] = None,
) -> Dict[str, Any]:
    ref = now_dt or datetime.now()
    day_prefix = ref.strftime("%Y-%m-%d")
    month_prefix = ref.strftime("%Y-%m")

    daily_row = conn.execute(
        """SELECT COALESCE(-SUM(amount), 0) AS total
           FROM transactions
           WHERE account_id = ? AND substr(date, 1, 10) = ?
             AND status = 'completed' AND type IN ('expense', 'reversal')""",
        (teen_account_id, day_prefix),
    ).fetchone()

    monthly_row = conn.execute(
        """SELECT COALESCE(-SUM(amount), 0) AS total
           FROM transactions
           WHERE account_id = ? AND substr(date, 1, 7) = ?
             AND status = 'completed' AND type IN ('expense', 'reversal')""",
        (teen_account_id, month_prefix),
    ).fetchone()

    cat_rows = conn.execute(
        """SELECT category, COALESCE(-SUM(amount), 0) AS total
           FROM transactions
           WHERE account_id = ? AND substr(date, 1, 7) = ?
             AND status = 'completed' AND type IN ('expense', 'reversal')
           GROUP BY category""",
        (teen_account_id, month_prefix),
    ).fetchall()

    return {
        "daily_spent": max(0, int(daily_row["total"])) if daily_row else 0,
        "monthly_spent": max(0, int(monthly_row["total"])) if monthly_row else 0,
        "category_spent": {r["category"]: max(0, int(r["total"])) for r in cat_rows},
    }


def get_teen_limit_usage(
    teen_account_id: str = "ACC-TEEN-01",
    actor: Optional[Actor] = None,
) -> Dict[str, Any]:
    """Return teen spend vs per-tx, daily, monthly, and per-category caps (paise)."""
    act = resolve_service_actor(actor)
    require_role(act, "parent", "teen", "system")
    require_access_to_account(act, teen_account_id)
    rows = execute_query("SELECT * FROM accounts WHERE id = ?", (teen_account_id,))
    if not rows:
        raise ValueError(f"Teen account not found: {teen_account_id}")
    teen = rows[0]

    with transaction() as conn:
        totals = _compute_teen_spend_totals(conn, teen_account_id)

    cat_limits = get_category_limits(teen_account_id, actor=act)
    cat_breakdown = []
    for cl in cat_limits:
        cat_name = cl["category"]
        cat_breakdown.append({
            "category": cat_name,
            "monthly_cap": int(cl["monthly_cap"]),
            "spent": totals["category_spent"].get(cat_name, 0),
        })

    return {
        "per_tx_limit": int(teen["spending_limit"]),
        "daily_limit": int(teen.get("daily_limit", 0) or 0),
        "daily_spent": totals["daily_spent"],
        "monthly_limit": int(teen.get("monthly_limit", 0) or 0),
        "monthly_spent": totals["monthly_spent"],
        "category_limits": cat_breakdown,
    }


def update_spending_limit(
    account_id: str,
    new_limit: int,
    idempotency_key: Optional[str] = None,
    actor: Optional[Union[Actor, str]] = "parent",
    auth: Optional[AuthContext] = None,
) -> int:
    act = _require_parent_role_and_access(auth, actor, account_id)
    audit_actor = actor_audit_str(actor, act)
    limit_paise = int(new_limit)
    if limit_paise < 0:
        raise ValueError("Spending limit cannot be negative")

    with transaction() as conn:
        cached = get_idempotent_result(conn, idempotency_key, "family.update_spending_limit")
        if cached is not None:
            return cached

        acc = conn.execute("SELECT id FROM accounts WHERE id = ?", (account_id,)).fetchone()
        if not acc:
            raise ValueError(f"Account not found: {account_id}")

        conn.execute("UPDATE accounts SET spending_limit = ? WHERE id = ?", (limit_paise, account_id))
        log_audit(
            conn,
            actor=audit_actor,
            action="update_spending_limit",
            entity="account",
            entity_id=account_id,
            details={"spending_limit": limit_paise},
        )
        save_idempotent_result(conn, idempotency_key, "family.update_spending_limit", limit_paise)
        return limit_paise


def update_daily_limit(
    account_id: str,
    new_limit: int,
    idempotency_key: Optional[str] = None,
    actor: Optional[Union[Actor, str]] = "parent",
    auth: Optional[AuthContext] = None,
) -> int:
    act = _require_parent_role_and_access(auth, actor, account_id)
    audit_actor = actor_audit_str(actor, act)
    limit_paise = int(new_limit)
    if limit_paise < 0:
        raise ValueError("Daily limit cannot be negative")

    with transaction() as conn:
        cached = get_idempotent_result(conn, idempotency_key, "family.update_daily_limit")
        if cached is not None:
            return cached

        acc = conn.execute("SELECT id FROM accounts WHERE id = ?", (account_id,)).fetchone()
        if not acc:
            raise ValueError(f"Account not found: {account_id}")

        conn.execute("UPDATE accounts SET daily_limit = ? WHERE id = ?", (limit_paise, account_id))
        log_audit(
            conn,
            actor=audit_actor,
            action="update_daily_limit",
            entity="account",
            entity_id=account_id,
            details={"daily_limit": limit_paise},
        )
        save_idempotent_result(conn, idempotency_key, "family.update_daily_limit", limit_paise)
        return limit_paise


def update_monthly_limit(
    account_id: str,
    new_limit: int,
    idempotency_key: Optional[str] = None,
    actor: Optional[Union[Actor, str]] = "parent",
    auth: Optional[AuthContext] = None,
) -> int:
    act = _require_parent_role_and_access(auth, actor, account_id)
    audit_actor = actor_audit_str(actor, act)
    limit_paise = int(new_limit)
    if limit_paise < 0:
        raise ValueError("Monthly limit cannot be negative")

    with transaction() as conn:
        cached = get_idempotent_result(conn, idempotency_key, "family.update_monthly_limit")
        if cached is not None:
            return cached

        acc = conn.execute("SELECT id FROM accounts WHERE id = ?", (account_id,)).fetchone()
        if not acc:
            raise ValueError(f"Account not found: {account_id}")

        conn.execute("UPDATE accounts SET monthly_limit = ? WHERE id = ?", (limit_paise, account_id))
        log_audit(
            conn,
            actor=audit_actor,
            action="update_monthly_limit",
            entity="account",
            entity_id=account_id,
            details={"monthly_limit": limit_paise},
        )
        save_idempotent_result(conn, idempotency_key, "family.update_monthly_limit", limit_paise)
        return limit_paise


def set_category_limit(
    account_id: str,
    category: str,
    monthly_cap: int,
    idempotency_key: Optional[str] = None,
    actor: Optional[Union[Actor, str]] = "parent",
    auth: Optional[AuthContext] = None,
) -> str:
    act = _require_parent_role_and_access(auth, actor, account_id)
    audit_actor = actor_audit_str(actor, act)
    cap_paise = int(monthly_cap)
    if cap_paise < 0:
        raise ValueError("Category monthly cap cannot be negative")
    if not category or not category.strip():
        raise ValueError("Category cannot be empty")
    clean_cat = category.strip()

    with transaction() as conn:
        cached = get_idempotent_result(conn, idempotency_key, "family.set_category_limit")
        if cached is not None:
            return cached

        acc = conn.execute("SELECT id FROM accounts WHERE id = ?", (account_id,)).fetchone()
        if not acc:
            raise ValueError(f"Account not found: {account_id}")

        limit_id = f"CLIM-{uuid.uuid4().hex[:6].upper()}"
        now_iso = datetime.now().isoformat()
        conn.execute(
            """INSERT INTO category_limits (id, account_id, category, monthly_cap, updated_at)
               VALUES (?, ?, ?, ?, ?)
               ON CONFLICT(account_id, category)
               DO UPDATE SET monthly_cap = excluded.monthly_cap, updated_at = excluded.updated_at""",
            (limit_id, account_id, clean_cat, cap_paise, now_iso),
        )
        actual_id = conn.execute(
            "SELECT id FROM category_limits WHERE account_id = ? AND category = ?",
            (account_id, clean_cat),
        ).fetchone()["id"]

        log_audit(
            conn,
            actor=audit_actor,
            action="set_category_limit",
            entity="category_limit",
            entity_id=actual_id,
            details={"account_id": account_id, "category": clean_cat, "monthly_cap": cap_paise},
        )
        save_idempotent_result(conn, idempotency_key, "family.set_category_limit", actual_id)
        return actual_id


def update_monthly_allowance(
    account_id: str,
    new_allowance: int,
    idempotency_key: Optional[str] = None,
    actor: Optional[Union[Actor, str]] = "parent",
    auth: Optional[AuthContext] = None,
) -> int:
    act = _require_parent_role_and_access(auth, actor, account_id)
    audit_actor = actor_audit_str(actor, act)
    allowance_paise = int(new_allowance)
    if allowance_paise < 0:
        raise ValueError("Monthly allowance cannot be negative")

    with transaction() as conn:
        cached = get_idempotent_result(conn, idempotency_key, "family.update_monthly_allowance")
        if cached is not None:
            return cached

        acc = conn.execute("SELECT id FROM accounts WHERE id = ?", (account_id,)).fetchone()
        if not acc:
            raise ValueError(f"Account not found: {account_id}")

        conn.execute("UPDATE accounts SET monthly_allowance = ? WHERE id = ?", (allowance_paise, account_id))
        log_audit(
            conn,
            actor=audit_actor,
            action="update_monthly_allowance",
            entity="account",
            entity_id=account_id,
            details={"monthly_allowance": allowance_paise},
        )
        save_idempotent_result(conn, idempotency_key, "family.update_monthly_allowance", allowance_paise)
        return allowance_paise


def disburse_allowance(
    parent_account_id: str,
    teen_account_id: str,
    amount: int,
    idempotency_key: Optional[str] = None,
    actor: Optional[Union[Actor, str]] = "parent",
    scheduled_monthly: bool = False,
    month_year: Optional[str] = None,
    auth: Optional[AuthContext] = None,
) -> Dict[str, Any]:
    """
    Atomically transfers allowance (paise) from parent to teenager account.
    Requires Parent role and family_links authorization. When scheduled_monthly=True,
    enforces the last_disbursed_month guard so it cannot be paid twice in the same month.
    """
    act = _require_parent_role_and_access(auth, actor, parent_account_id, teen_account_id)
    audit_actor = actor_audit_str(actor, act)
    amount_paise = int(amount)
    if amount_paise <= 0:
        raise ValueError("Allowance amount must be positive paise")

    target_month = month_year or datetime.now().strftime("%Y-%m")

    with transaction() as conn:
        cached = get_idempotent_result(conn, idempotency_key, "family.disburse_allowance")
        if cached is not None:
            return cached

        locked = {row["id"]: row for row in lock_accounts(conn, [parent_account_id, teen_account_id])}
        parent = locked.get(parent_account_id)
        teen = locked.get(teen_account_id)
        if not parent or not teen:
            raise ValueError("Parent or teen account not found")

        if scheduled_monthly and teen["last_disbursed_month"] == target_month:
            raise ValueError(
                f"Monthly allowance for {target_month} has already been disbursed to {teen_account_id}"
            )

        if parent["balance"] < amount_paise:
            raise InsufficientFunds(
                f"Insufficient balance in {parent_account_id}: balance={parent['balance']} paise, requested={amount_paise} paise"
            )

        conn.execute("UPDATE accounts SET balance = balance - ? WHERE id = ?", (amount_paise, parent_account_id))
        if scheduled_monthly:
            conn.execute(
                "UPDATE accounts SET balance = balance + ?, last_disbursed_month = ? WHERE id = ?",
                (amount_paise, target_month, teen_account_id),
            )
        else:
            conn.execute(
                "UPDATE accounts SET balance = balance + ? WHERE id = ?",
                (amount_paise, teen_account_id),
            )

        now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        now_iso = datetime.now().isoformat()
        tx_parent = f"TX-PRNT-{uuid.uuid4().hex[:6].upper()}"
        parent_tx = {
            "id": tx_parent,
            "account_id": parent_account_id,
            "date": now_str,
            "description": "Teen Allowance Disbursal",
            "amount": -amount_paise,
            "category": "Family Allowance",
            "type": "transfer",
            "status": "completed",
            "counterparty": "Teen Account",
            "payment_method": "Internal Transfer",
        }
        p_flags = evaluate_pre_insert_flags(conn, parent_account_id, parent_tx)
        conn.execute(
            """INSERT INTO transactions
               (id, account_id, date, description, amount, category, type, status,
                counterparty, merchant, payment_method, is_suspicious, is_duplicate,
                approval_id, idempotency_key, reversal_of, created_at)
               VALUES (?, ?, ?, 'Teen Allowance Disbursal', ?, 'Family Allowance', 'transfer', 'completed',
                       'Teen Account', 'Teen Account', 'Internal Transfer', ?, ?, NULL, ?, NULL, ?)""",
            (tx_parent, parent_account_id, now_str, -amount_paise, p_flags["is_suspicious"], p_flags["is_duplicate"], idempotency_key, now_iso),
        )
        emit_post_insert_alerts(conn, parent_account_id, parent_tx, p_flags)

        tx_teen = f"TX-TEEN-{uuid.uuid4().hex[:6].upper()}"
        conn.execute(
            """INSERT INTO transactions
               (id, account_id, date, description, amount, category, type, status,
                counterparty, merchant, payment_method, is_suspicious, is_duplicate,
                approval_id, idempotency_key, reversal_of, created_at)
               VALUES (?, ?, ?, 'Monthly Allowance from Parent', ?, 'Allowance', 'income', 'completed',
                       'Parent Account', 'Parent Account', 'Internal Transfer', 0, 0, NULL, NULL, NULL, ?)""",
            (tx_teen, teen_account_id, now_str, amount_paise, now_iso),
        )

        result = {
            "parent_tx_id": tx_parent,
            "teen_tx_id": tx_teen,
            "amount": amount_paise,
            "month_year": target_month if scheduled_monthly else None,
        }
        log_audit(
            conn,
            actor=audit_actor,
            action="disburse_monthly_allowance" if scheduled_monthly else "disburse_allowance",
            entity="account",
            entity_id=teen_account_id,
            details={
                "parent_account_id": parent_account_id,
                "teen_account_id": teen_account_id,
                "amount": amount_paise,
                "parent_tx_id": tx_parent,
                "teen_tx_id": tx_teen,
                "scheduled_monthly": scheduled_monthly,
                "month_year": target_month,
            },
        )
        save_idempotent_result(conn, idempotency_key, "family.disburse_allowance", result)
        return result


def disburse_monthly_allowance(
    parent_account_id: str = "ACC-PARENT-01",
    teen_account_id: str = "ACC-TEEN-01",
    month_year: Optional[str] = None,
    idempotency_key: Optional[str] = None,
    actor: Optional[Union[Actor, str]] = "parent",
    auth: Optional[AuthContext] = None,
) -> Dict[str, Any]:
    """Disburse the teen's configured monthly_allowance once per calendar month."""
    _require_parent_role_and_access(auth, actor, parent_account_id, teen_account_id)
    teen_rows = execute_query("SELECT monthly_allowance FROM accounts WHERE id = ?", (teen_account_id,))
    if not teen_rows:
        raise ValueError(f"Teen account not found: {teen_account_id}")
    allowance = int(teen_rows[0]["monthly_allowance"])
    if allowance <= 0:
        raise ValueError("Configured monthly_allowance must be positive")
    return disburse_allowance(
        parent_account_id=parent_account_id,
        teen_account_id=teen_account_id,
        amount=allowance,
        idempotency_key=idempotency_key,
        actor=actor,
        scheduled_monthly=True,
        month_year=month_year,
        auth=auth,
    )


def request_teen_transaction(
    teen_account_id: str,
    parent_account_id: str,
    amount: int,
    description: str,
    category: Optional[str] = None,
    counterparty: str = "",
    merchant: Optional[str] = None,
    ttl_hours: int = 48,
    idempotency_key: Optional[str] = None,
    actor: Optional[Union[Actor, str]] = None,
) -> Tuple[bool, str, str]:
    """
    Evaluates a teen transaction (paise) against balance and ALL 4 limit tiers:
    1. Per-transaction limit (spending_limit)
    2. Daily limit (daily_limit)
    3. Monthly limit (monthly_limit)
    4. Category monthly cap (category_limits)
    Runs duplicate, anomaly, and budget checks and stores a real merchant field.
    """
    act = resolve_service_actor(actor)
    require_role(act, "teen", "parent", "system")
    require_access_to_account(act, teen_account_id)
    audit_actor = actor_audit_str(actor, act)
    amount_paise = int(amount)
    if amount_paise <= 0:
        raise ValueError("Transaction amount must be positive paise")

    resolved_merchant = (merchant or counterparty or description).strip()
    resolved_counterparty = (counterparty or resolved_merchant).strip()

    with transaction() as conn:
        cached = get_idempotent_result(conn, idempotency_key, "family.request_teen_transaction")
        if cached is not None:
            return tuple(cached)

        locked = {row["id"]: row for row in lock_accounts(conn, [teen_account_id, parent_account_id])}
        teen = locked.get(teen_account_id)
        if not teen:
            raise ValueError(f"Teen account not found: {teen_account_id}")
        parent = locked.get(parent_account_id)
        if not parent:
            raise ValueError(f"Parent account not found: {parent_account_id}")

        if not category or category in ("Auto-Detect", "Auto-Detect (AI)"):
            category, _ = intelligent_categorize(description, resolved_merchant, conn=conn)

        balance = int(teen["balance"])
        if balance < amount_paise:
            raise InsufficientFunds(
                f"Insufficient funds in {teen_account_id}: balance={balance} paise, requested={amount_paise} paise"
            )

        now_dt = datetime.now()
        now_str = now_dt.strftime("%Y-%m-%d %H:%M:%S")
        now_iso = now_dt.isoformat()

        totals = _compute_teen_spend_totals(conn, teen_account_id, now_dt=now_dt)
        exceeded_reasons: List[str] = []

        per_tx_limit = int(teen["spending_limit"] or 0)
        if per_tx_limit > 0 and amount_paise > per_tx_limit:
            exceeded_reasons.append(
                f"Per-transaction limit ({fmt_inr(per_tx_limit, decimals=0)})"
            )

        daily_limit = int(teen["daily_limit"] or 0)
        if daily_limit > 0 and (totals["daily_spent"] + amount_paise) > daily_limit:
            exceeded_reasons.append(
                f"Daily limit ({fmt_inr(daily_limit, decimals=0)})"
            )

        monthly_limit = int(teen["monthly_limit"] or 0)
        if monthly_limit > 0 and (totals["monthly_spent"] + amount_paise) > monthly_limit:
            exceeded_reasons.append(
                f"Monthly limit ({fmt_inr(monthly_limit, decimals=0)})"
            )

        cat_cap_row = conn.execute(
            "SELECT monthly_cap FROM category_limits WHERE account_id = ? AND category = ?",
            (teen_account_id, category),
        ).fetchone()
        if cat_cap_row and int(cat_cap_row["monthly_cap"]) > 0:
            cat_cap = int(cat_cap_row["monthly_cap"])
            cat_spent = totals["category_spent"].get(category, 0)
            if (cat_spent + amount_paise) > cat_cap:
                exceeded_reasons.append(
                    f"Category limit for {category} ({fmt_inr(cat_cap, decimals=0)})"
                )

        if not exceeded_reasons:
            tx_id = f"TX-TEEN-{uuid.uuid4().hex[:6].upper()}"
            candidate_tx = {
                "id": tx_id,
                "account_id": teen_account_id,
                "date": now_str,
                "description": description,
                "amount": -amount_paise,
                "category": category,
                "type": "expense",
                "status": "completed",
                "counterparty": resolved_counterparty,
                "merchant": resolved_merchant,
                "payment_method": "Card",
            }
            flags = evaluate_pre_insert_flags(conn, teen_account_id, candidate_tx)
            tx_status = "flagged" if flags["is_duplicate"] else "completed"
            candidate_tx["status"] = tx_status

            conn.execute(
                """INSERT INTO transactions
                   (id, account_id, date, description, amount, category, type, status,
                    counterparty, merchant, payment_method, is_suspicious, is_duplicate,
                    approval_id, idempotency_key, reversal_of, created_at)
                   VALUES (?, ?, ?, ?, ?, ?, 'expense', ?, ?, ?, 'Card', ?, ?, NULL, ?, NULL, ?)""",
                (
                    tx_id,
                    teen_account_id,
                    now_str,
                    description,
                    -amount_paise,
                    category,
                    tx_status,
                    resolved_counterparty,
                    resolved_merchant,
                    flags["is_suspicious"],
                    flags["is_duplicate"],
                    idempotency_key,
                    now_iso,
                ),
            )
            if tx_status == "completed":
                conn.execute(
                    "UPDATE accounts SET balance = balance - ? WHERE id = ?",
                    (amount_paise, teen_account_id),
                )
            emit_post_insert_alerts(conn, teen_account_id, candidate_tx, flags)

            if tx_status == "flagged":
                result = [
                    False,
                    f"Transaction flagged as a potential duplicate ({fmt_inr(amount_paise)}). Review required.",
                    tx_id,
                ]
            else:
                result = [
                    True,
                    f"Transaction approved automatically ({fmt_inr(amount_paise)} within all limits).",
                    tx_id,
                ]
            log_audit(
                conn,
                actor=audit_actor,
                action="teen_auto_approved_spend",
                entity="transaction",
                entity_id=tx_id,
                details={
                    "teen_account_id": teen_account_id,
                    "amount": amount_paise,
                    "category": category,
                    "merchant": resolved_merchant,
                    "status": tx_status,
                },
            )
            save_idempotent_result(conn, idempotency_key, "family.request_teen_transaction", result)
            return tuple(result)

        # Exceeded one or more limits -> pending parent approval with 48h expiry
        apr_id = f"APR-{uuid.uuid4().hex[:6].upper()}"
        tx_id = f"TX-TEEN-{uuid.uuid4().hex[:6].upper()}"
        expires_at = (now_dt + timedelta(hours=ttl_hours)).strftime("%Y-%m-%d %H:%M:%S")
        limit_reason = "; ".join(exceeded_reasons)

        candidate_tx = {
            "id": tx_id,
            "account_id": teen_account_id,
            "date": now_str,
            "description": description,
            "amount": -amount_paise,
            "category": category,
            "type": "expense",
            "status": "pending_approval",
            "counterparty": resolved_counterparty,
            "merchant": resolved_merchant,
            "payment_method": "Card",
        }
        flags = evaluate_pre_insert_flags(conn, teen_account_id, candidate_tx)

        conn.execute(
            """INSERT INTO transactions
               (id, account_id, date, description, amount, category, type, status,
                counterparty, merchant, payment_method, is_suspicious, is_duplicate,
                approval_id, idempotency_key, reversal_of, created_at)
               VALUES (?, ?, ?, ?, ?, ?, 'expense', 'pending_approval', ?, ?, 'Card', ?, ?, ?, ?, NULL, ?)""",
            (
                tx_id,
                teen_account_id,
                now_str,
                description,
                -amount_paise,
                category,
                resolved_counterparty,
                resolved_merchant,
                flags["is_suspicious"],
                flags["is_duplicate"],
                apr_id,
                idempotency_key,
                now_iso,
            ),
        )
        conn.execute(
            """INSERT INTO family_approvals
               (id, teen_account_id, parent_account_id, amount, description, merchant, category, status,
                requested_at, expires_at, reviewed_at, parent_notes, limit_reason, linked_tx_id)
               VALUES (?, ?, ?, ?, ?, ?, ?, 'pending', ?, ?, NULL, '', ?, ?)""",
            (
                apr_id,
                teen_account_id,
                parent_account_id,
                amount_paise,
                description,
                resolved_merchant,
                category,
                now_str,
                expires_at,
                limit_reason,
                tx_id,
            ),
        )
        emit_post_insert_alerts(conn, teen_account_id, candidate_tx, flags)

        alt_id = f"ALT-{uuid.uuid4().hex[:6].upper()}"
        conn.execute(
            """INSERT OR IGNORE INTO ai_alerts (id, account_id, alert_type, severity, title, message, related_id, created_at, status)
               VALUES (?, ?, 'budget_overrun', 'medium', 'Parent Approval Required', ?, ?, ?, 'active')""",
            (
                alt_id,
                teen_account_id,
                f"Transaction of {fmt_inr(amount_paise)} at {resolved_merchant} exceeded: {limit_reason}.",
                apr_id,
                now_str,
            ),
        )

        result = [
            False,
            f"Transaction exceeded {limit_reason}. Sent to parent for review (expires {expires_at}).",
            apr_id,
        ]
        log_audit(
            conn,
            actor=audit_actor,
            action="request_teen_approval",
            entity="family_approval",
            entity_id=apr_id,
            details={
                "teen_account_id": teen_account_id,
                "amount": amount_paise,
                "merchant": resolved_merchant,
                "limit_reason": limit_reason,
                "expires_at": expires_at,
                "linked_tx_id": tx_id,
            },
        )
        save_idempotent_result(conn, idempotency_key, "family.request_teen_transaction", result)
        return tuple(result)


def expire_stale_approvals(now_dt: Optional[datetime] = None) -> List[str]:
    """
    Expires pending approvals whose expires_at timestamp has passed and marks their
    linked pending_approval transactions as rejected. Safe to call on every app load.
    """
    ref = now_dt or datetime.now()
    now_str = ref.strftime("%Y-%m-%d %H:%M:%S")
    expired_ids: List[str] = []

    with transaction() as conn:
        stale = conn.execute(
            """SELECT * FROM family_approvals
               WHERE status = 'pending' AND expires_at IS NOT NULL AND expires_at <= ?""",
            (now_str,),
        ).fetchall()

        for appr in stale:
            conn.execute(
                """UPDATE family_approvals
                   SET status = 'expired', reviewed_at = ?, parent_notes = 'Expired after 48h without review'
                   WHERE id = ? AND status = 'pending'""",
                (now_str, appr["id"]),
            )
            if appr["linked_tx_id"]:
                conn.execute(
                    "UPDATE transactions SET status = 'rejected' WHERE id = ? AND status = 'pending_approval'",
                    (appr["linked_tx_id"],),
                )
            conn.execute(
                "UPDATE ai_alerts SET status = 'resolved' WHERE related_id = ? AND alert_type = 'budget_overrun'",
                (appr["id"],),
            )
            log_audit(
                conn,
                actor="system",
                action="expire_stale_approval",
                entity="family_approval",
                entity_id=appr["id"],
                details={"linked_tx_id": appr["linked_tx_id"], "expires_at": appr["expires_at"]},
            )
            expired_ids.append(appr["id"])

    return expired_ids


def get_pending_approvals(
    parent_account_id: str = "ACC-PARENT-01",
    auth: Optional[AuthContext] = None,
    actor: Optional[Actor] = None,
) -> List[Dict[str, Any]]:
    """Only a Parent may view the parent approval queue, scoped to linked teens."""
    act = _require_parent_role_and_access(auth, actor, parent_account_id)
    expire_stale_approvals()
    rows = execute_query(
        "SELECT * FROM family_approvals WHERE parent_account_id = ? AND status = 'pending' ORDER BY requested_at DESC",
        (parent_account_id,),
    )
    if act.role == "system" or act.user_id.startswith("LEGACY-PIN"):
        return rows
    allowed = set(get_accessible_account_ids(act))
    return [r for r in rows if r["teen_account_id"] in allowed]


def review_approval(
    approval_id: str,
    action: str,
    parent_notes: str = "",
    idempotency_key: Optional[str] = None,
    actor: Optional[Union[Actor, str]] = "parent",
    auth: Optional[AuthContext] = None,
    pin: Optional[str] = None,
) -> bool:
    """
    Atomically reviews a pending approval ('approved' or 'rejected').
    Requires Parent role, parent 4-digit PIN verification, linked teen authorization,
    status='pending', non-expired request, and re-checks teen balance at approval time.
    """
    act = _require_parent_role_and_access(auth, actor, pin=pin, require_pin=True)
    audit_actor = actor_audit_str(actor, act)
    if action not in ("approved", "rejected"):
        raise ValueError(f"Invalid approval action: {action!r}")

    with transaction() as conn:
        cached = get_idempotent_result(conn, idempotency_key, "family.review_approval")
        if cached is not None:
            return cached

        appr = conn.execute(
            "SELECT * FROM family_approvals WHERE id = ?",
            (approval_id,),
        ).fetchone()
        if not appr:
            raise ValueError(f"Approval request not found: {approval_id}")
        require_access_to_account(act, appr["parent_account_id"])
        require_access_to_account(act, appr["teen_account_id"])

        if appr["status"] != "pending":
            raise InvalidApprovalState(
                f"Approval {approval_id} already has status '{appr['status']}' and cannot be reviewed again"
            )

        now_dt = datetime.now()
        now_str = now_dt.strftime("%Y-%m-%d %H:%M:%S")
        if appr["expires_at"] and appr["expires_at"] <= now_str:
            conn.execute(
                "UPDATE family_approvals SET status = 'expired', reviewed_at = ?, parent_notes = 'Expired before review' WHERE id = ? AND status = 'pending'",
                (now_str, approval_id),
            )
            if appr["linked_tx_id"]:
                conn.execute(
                    "UPDATE transactions SET status = 'rejected' WHERE id = ? AND status = 'pending_approval'",
                    (appr["linked_tx_id"],),
                )
            raise InvalidApprovalState(f"Approval {approval_id} has expired and cannot be reviewed")

        linked_tx_id = appr["linked_tx_id"]
        if not linked_tx_id:
            raise InvalidApprovalState(f"Approval {approval_id} has no linked transaction ID")

        linked_tx = conn.execute(
            "SELECT * FROM transactions WHERE id = ?",
            (linked_tx_id,),
        ).fetchone()
        if not linked_tx or linked_tx["status"] != "pending_approval":
            raise InvalidApprovalState(
                f"Linked transaction {linked_tx_id} is not in 'pending_approval' state"
            )

        amount_paise = int(appr["amount"])

        if action == "approved":
            locked = lock_accounts(conn, [appr["teen_account_id"]])
            teen = locked[0] if locked else None
            if not teen:
                raise ValueError(f"Teen account not found: {appr['teen_account_id']}")
            if teen["balance"] < amount_paise:
                raise InsufficientFunds(
                    f"Insufficient balance in {appr['teen_account_id']} at approval time: "
                    f"balance={teen['balance']} paise, required={amount_paise} paise"
                )

            conn.execute(
                "UPDATE accounts SET balance = balance - ? WHERE id = ?",
                (amount_paise, appr["teen_account_id"]),
            )
            tx_cur = conn.execute(
                "UPDATE transactions SET status = 'completed' WHERE id = ? AND status = 'pending_approval'",
                (linked_tx_id,),
            )
            if tx_cur.rowcount != 1:
                raise InvalidApprovalState(f"Failed to transition linked transaction {linked_tx_id} to completed")

            apr_cur = conn.execute(
                "UPDATE family_approvals SET status = 'approved', reviewed_at = ?, parent_notes = ? WHERE id = ? AND status = 'pending'",
                (now_str, parent_notes, approval_id),
            )
            if apr_cur.rowcount != 1:
                raise InvalidApprovalState(f"Approval {approval_id} is no longer pending")

            check_budget_and_alert(conn, appr["teen_account_id"], linked_tx["category"], linked_tx["date"][:7])
        else:
            tx_cur = conn.execute(
                "UPDATE transactions SET status = 'rejected' WHERE id = ? AND status = 'pending_approval'",
                (linked_tx_id,),
            )
            if tx_cur.rowcount != 1:
                raise InvalidApprovalState(f"Failed to transition linked transaction {linked_tx_id} to rejected")

            apr_cur = conn.execute(
                "UPDATE family_approvals SET status = 'rejected', reviewed_at = ?, parent_notes = ? WHERE id = ? AND status = 'pending'",
                (now_str, parent_notes, approval_id),
            )
            if apr_cur.rowcount != 1:
                raise InvalidApprovalState(f"Approval {approval_id} is no longer pending")

        conn.execute(
            "UPDATE ai_alerts SET status = 'resolved' WHERE related_id = ? AND alert_type = 'budget_overrun'",
            (approval_id,),
        )
        log_audit(
            conn,
            actor=audit_actor,
            action=f"review_approval_{action}",
            entity="family_approval",
            entity_id=approval_id,
            details={
                "linked_tx_id": linked_tx_id,
                "teen_account_id": appr["teen_account_id"],
                "amount": amount_paise,
                "parent_notes": parent_notes,
            },
        )
        save_idempotent_result(conn, idempotency_key, "family.review_approval", True)
        return True
