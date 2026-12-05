"""
FinSphere AI - Personal Finance Module
Manages transactions, auto-categorization, query-computed monthly budgets,
savings goals, reversals, and spending analytics.
All monetary values are integer paise (1 INR = 100 paise).
"""

from datetime import datetime
from typing import Any, Dict, List, Optional, Union
import uuid

from finsphere.database.db import (
    execute_query,
    get_idempotent_result,
    lock_accounts,
    log_audit,
    save_idempotent_result,
    transaction,
)
from finsphere.exceptions import InsufficientFunds
from finsphere.modules.ai_engine import intelligent_categorize
from finsphere.modules.auth import (
    Actor,
    actor_audit_str,
    require_access_to_account,
    require_role,
    resolve_service_actor,
)
from finsphere.modules.pipeline import (
    check_budget_and_alert,
    emit_post_insert_alerts,
    evaluate_pre_insert_flags,
)


def get_personal_account(
    account_id: str = "ACC-PERS-01",
    actor: Optional[Actor] = None,
) -> Optional[Dict[str, Any]]:
    act = resolve_service_actor(actor)
    require_access_to_account(act, account_id)
    rows = execute_query("SELECT * FROM accounts WHERE id = ?", (account_id,))
    return rows[0] if rows else None


def get_transactions(
    account_id: str = "ACC-PERS-01",
    limit: int = 100,
    actor: Optional[Actor] = None,
) -> List[Dict[str, Any]]:
    act = resolve_service_actor(actor)
    require_access_to_account(act, account_id)
    return execute_query(
        "SELECT * FROM transactions WHERE account_id = ? ORDER BY date DESC LIMIT ?",
        (account_id, limit),
    )


def add_transaction(
    account_id: str,
    description: str,
    amount: int,
    tx_type: str,  # 'income' or 'expense'
    category: Optional[str] = None,
    counterparty: str = "",
    payment_method: str = "UPI",
    tx_date: Optional[str] = None,
    idempotency_key: Optional[str] = None,
    actor: Optional[Union[Actor, str]] = None,
) -> Dict[str, Any]:
    """
    Atomically adds a transaction (amount in integer paise), enforces overdraft protection
    on expenses, runs duplicate/anomaly/budget checks, and emits deduplicated ai_alerts.
    Duplicates are saved with status='flagged' (requiring Confirm or Dismiss).
    """
    act = resolve_service_actor(actor)
    require_role(act, "individual", "parent", "business_owner", "system")
    require_access_to_account(act, account_id)
    audit_actor = actor_audit_str(actor, act)
    amount_paise = int(amount)
    if amount_paise <= 0:
        raise ValueError("Transaction amount must be a positive integer in paise")
    if tx_type not in ("income", "expense"):
        raise ValueError(f"Unsupported transaction type: {tx_type!r}")

    if not tx_date:
        tx_date = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

    final_amount = -amount_paise if tx_type == "expense" else amount_paise

    with transaction() as conn:
        cached = get_idempotent_result(conn, idempotency_key, "personal.add_transaction")
        if cached is not None:
            return cached

        locked = lock_accounts(conn, [account_id])
        acc = locked[0] if locked else None
        if not acc:
            raise ValueError(f"Account not found: {account_id}")

        if tx_type == "expense" and acc["balance"] < amount_paise:
            raise InsufficientFunds(
                f"Insufficient balance in {account_id}: balance={acc['balance']} paise, requested={amount_paise} paise"
            )

        confidence = 1.0
        if not category or category in ("Auto-Detect", "Auto-Detect (AI)"):
            category, confidence = intelligent_categorize(description, counterparty, conn=conn)

        tx_id = f"TX-{uuid.uuid4().hex[:8].upper()}"
        now_iso = datetime.now().isoformat()

        candidate_tx = {
            "id": tx_id,
            "account_id": account_id,
            "date": tx_date,
            "description": description,
            "amount": final_amount,
            "category": category,
            "type": tx_type,
            "status": "completed",
            "counterparty": counterparty,
            "payment_method": payment_method,
        }
        flags = evaluate_pre_insert_flags(conn, account_id, candidate_tx)
        tx_status = "flagged" if flags["is_duplicate"] else "completed"
        candidate_tx["status"] = tx_status

        conn.execute(
            """INSERT INTO transactions
               (id, account_id, date, description, amount, category, type, status,
                counterparty, payment_method, is_suspicious, is_duplicate,
                approval_id, idempotency_key, reversal_of, created_at)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, NULL, ?, NULL, ?)""",
            (
                tx_id,
                account_id,
                tx_date,
                description,
                final_amount,
                category,
                tx_type,
                tx_status,
                counterparty,
                payment_method,
                flags["is_suspicious"],
                flags["is_duplicate"],
                idempotency_key,
                now_iso,
            ),
        )

        # Balance changes only when completed (flagged duplicates await Confirm/Dismiss)
        if tx_status == "completed":
            conn.execute(
                "UPDATE accounts SET balance = balance + ? WHERE id = ?",
                (final_amount, account_id),
            )

        alert_ids = emit_post_insert_alerts(conn, account_id, candidate_tx, flags)

        result = {
            "id": tx_id,
            "amount": final_amount,
            "category": category,
            "confidence": confidence,
            "date": tx_date,
            "status": tx_status,
            "is_duplicate": flags["is_duplicate"],
            "is_suspicious": flags["is_suspicious"],
            "alert_ids": alert_ids,
        }

        log_audit(
            conn,
            actor=audit_actor,
            action="add_transaction",
            entity="transaction",
            entity_id=tx_id,
            details={
                "account_id": account_id,
                "amount": final_amount,
                "category": category,
                "tx_type": tx_type,
                "status": tx_status,
                "idempotency_key": idempotency_key,
            },
        )
        save_idempotent_result(conn, idempotency_key, "personal.add_transaction", result)
        return result


def reverse_transaction(
    tx_id: str,
    reason: str = "Reversal",
    idempotency_key: Optional[str] = None,
    actor: Optional[Union[Actor, str]] = None,
) -> Dict[str, Any]:
    """
    Posts an offsetting reversal ledger row without editing or deleting the original row.
    """
    act = resolve_service_actor(actor)
    require_role(act, "individual", "parent", "business_owner", "system")
    audit_actor = actor_audit_str(actor, act)
    with transaction() as conn:
        cached = get_idempotent_result(conn, idempotency_key, "personal.reverse_transaction")
        if cached is not None:
            return cached

        orig = conn.execute("SELECT * FROM transactions WHERE id = ?", (tx_id,)).fetchone()
        if not orig:
            raise ValueError(f"Transaction not found: {tx_id}")
        require_access_to_account(act, orig["account_id"])
        if orig["status"] != "completed":
            raise ValueError(f"Only completed transactions can be reversed (status={orig['status']!r})")

        existing_rev = conn.execute(
            "SELECT id FROM transactions WHERE reversal_of = ?", (tx_id,)
        ).fetchone()
        if existing_rev:
            raise ValueError(f"Transaction {tx_id} has already been reversed by {existing_rev['id']}")

        reversal_amount = -int(orig["amount"])
        locked = lock_accounts(conn, [orig["account_id"]])
        acc = locked[0] if locked else None
        if not acc:
            raise ValueError(f"Account not found: {orig['account_id']}")

        if reversal_amount < 0 and acc["balance"] < abs(reversal_amount):
            raise InsufficientFunds(
                f"Insufficient balance in {orig['account_id']} to reverse credit {tx_id}"
            )

        rev_id = f"TX-REV-{uuid.uuid4().hex[:8].upper()}"
        now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

        conn.execute(
            """INSERT INTO transactions
               (id, account_id, date, description, amount, category, type, status,
                counterparty, payment_method, is_suspicious, is_duplicate,
                approval_id, idempotency_key, reversal_of, created_at)
               VALUES (?, ?, ?, ?, ?, ?, 'reversal', 'completed', ?, ?, 0, 0, NULL, ?, ?, ?)""",
            (
                rev_id,
                orig["account_id"],
                now_str,
                f"Reversal ({reason}): {orig['description']}",
                reversal_amount,
                orig["category"],
                orig["counterparty"],
                orig["payment_method"],
                idempotency_key,
                tx_id,
                datetime.now().isoformat(),
            ),
        )

        conn.execute(
            "UPDATE accounts SET balance = balance + ? WHERE id = ?",
            (reversal_amount, orig["account_id"]),
        )

        result = {
            "id": rev_id,
            "reversal_of": tx_id,
            "account_id": orig["account_id"],
            "amount": reversal_amount,
        }
        log_audit(
            conn,
            actor=audit_actor,
            action="reverse_transaction",
            entity="transaction",
            entity_id=rev_id,
            details={"reversal_of": tx_id, "amount": reversal_amount, "reason": reason},
        )
        save_idempotent_result(conn, idempotency_key, "personal.reverse_transaction", result)
        return result


def get_budgets(
    account_id: str = "ACC-PERS-01",
    month_year: Optional[str] = None,
    actor: Optional[Actor] = None,
) -> List[Dict[str, Any]]:
    """
    Fetch budgets for any account with spent_amount computed dynamically from
    completed ledger transactions (never relying on a stored counter).
    """
    act = resolve_service_actor(actor)
    require_access_to_account(act, account_id)
    if not month_year:
        month_year = datetime.now().strftime("%Y-%m")
    rows = execute_query(
        """SELECT b.id, b.account_id, b.category, b.month_year, b.allocated_amount,
                  MAX(0, COALESCE((
                      SELECT -SUM(t.amount)
                      FROM transactions t
                      WHERE t.account_id = b.account_id
                        AND t.category = b.category
                        AND substr(t.date, 1, 7) = b.month_year
                        AND t.status = 'completed'
                        AND t.type IN ('expense', 'reversal')
                  ), 0)) AS spent_amount
           FROM budgets b
           WHERE b.account_id = ? AND b.month_year = ?
           ORDER BY b.allocated_amount DESC""",
        (account_id, month_year),
    )
    return [{**r, "spent_amount": int(r["spent_amount"]), "allocated_amount": int(r["allocated_amount"])} for r in rows]


def set_budget(
    account_id: str,
    category: str,
    allocated_amount: int,
    month_year: Optional[str] = None,
    idempotency_key: Optional[str] = None,
    actor: Optional[Union[Actor, str]] = None,
) -> str:
    act = resolve_service_actor(actor)
    require_role(act, "individual", "parent", "business_owner", "system")
    require_access_to_account(act, account_id)
    audit_actor = actor_audit_str(actor, act)
    amount_paise = int(allocated_amount)
    if amount_paise <= 0:
        raise ValueError("Budget allocated_amount must be positive paise")
    if not month_year:
        month_year = datetime.now().strftime("%Y-%m")

    with transaction() as conn:
        cached = get_idempotent_result(conn, idempotency_key, "personal.set_budget")
        if cached is not None:
            return cached

        acc = conn.execute("SELECT id FROM accounts WHERE id = ?", (account_id,)).fetchone()
        if not acc:
            raise ValueError(f"Account not found: {account_id}")

        budget_id = f"B-{uuid.uuid4().hex[:6].upper()}"
        conn.execute(
            """INSERT INTO budgets (id, account_id, category, month_year, allocated_amount, spent_amount)
               VALUES (?, ?, ?, ?, ?, 0)
               ON CONFLICT(account_id, category, month_year)
               DO UPDATE SET allocated_amount = excluded.allocated_amount""",
            (budget_id, account_id, category, month_year, amount_paise),
        )
        row = conn.execute(
            "SELECT id FROM budgets WHERE account_id = ? AND category = ? AND month_year = ?",
            (account_id, category, month_year),
        ).fetchone()
        actual_id = row["id"]

        check_budget_and_alert(conn, account_id, category, month_year)

        log_audit(
            conn,
            actor=audit_actor,
            action="set_budget",
            entity="budget",
            entity_id=actual_id,
            details={"account_id": account_id, "category": category, "month_year": month_year, "allocated_amount": amount_paise},
        )
        save_idempotent_result(conn, idempotency_key, "personal.set_budget", actual_id)
        return actual_id


def get_savings_goals(
    account_id: str = "ACC-PERS-01",
    actor: Optional[Actor] = None,
) -> List[Dict[str, Any]]:
    act = resolve_service_actor(actor)
    require_access_to_account(act, account_id)
    return execute_query(
        "SELECT * FROM savings_goals WHERE account_id = ? ORDER BY target_date ASC",
        (account_id,),
    )


def add_savings_goal(
    account_id: str,
    title: str,
    target_amount: int,
    target_date: str,
    category: str = "General",
    idempotency_key: Optional[str] = None,
    actor: Optional[Union[Actor, str]] = None,
) -> str:
    act = resolve_service_actor(actor)
    require_role(act, "individual", "parent", "business_owner", "system")
    require_access_to_account(act, account_id)
    audit_actor = actor_audit_str(actor, act)
    target_paise = int(target_amount)
    if target_paise <= 0:
        raise ValueError("Target amount must be positive paise")

    with transaction() as conn:
        cached = get_idempotent_result(conn, idempotency_key, "personal.add_savings_goal")
        if cached is not None:
            return cached

        acc = conn.execute("SELECT id FROM accounts WHERE id = ?", (account_id,)).fetchone()
        if not acc:
            raise ValueError(f"Account not found: {account_id}")

        goal_id = f"G-{uuid.uuid4().hex[:6].upper()}"
        conn.execute(
            """INSERT INTO savings_goals (id, account_id, title, target_amount, current_amount, target_date, category, status)
               VALUES (?, ?, ?, ?, 0, ?, ?, 'active')""",
            (goal_id, account_id, title, target_paise, target_date, category),
        )
        log_audit(
            conn,
            actor=audit_actor,
            action="add_savings_goal",
            entity="savings_goal",
            entity_id=goal_id,
            details={"account_id": account_id, "title": title, "target_amount": target_paise},
        )
        save_idempotent_result(conn, idempotency_key, "personal.add_savings_goal", goal_id)
        return goal_id


def contribute_to_goal(
    goal_id: str,
    amount: int,
    account_id: str,
    idempotency_key: Optional[str] = None,
    actor: Optional[Union[Actor, str]] = None,
) -> str:
    """Atomically transfers integer paise from account balance into savings goal."""
    act = resolve_service_actor(actor)
    require_role(act, "individual", "parent", "business_owner", "system")
    require_access_to_account(act, account_id)
    audit_actor = actor_audit_str(actor, act)
    amount_paise = int(amount)
    if amount_paise <= 0:
        raise ValueError("Contribution amount must be positive paise")

    with transaction() as conn:
        cached = get_idempotent_result(conn, idempotency_key, "personal.contribute_to_goal")
        if cached is not None:
            return cached

        locked = lock_accounts(conn, [account_id])
        acc = locked[0] if locked else None
        if not acc:
            raise ValueError(f"Account not found: {account_id}")
        if acc["balance"] < amount_paise:
            raise InsufficientFunds(
                f"Insufficient balance in {account_id}: balance={acc['balance']} paise, requested={amount_paise} paise"
            )

        goal = conn.execute("SELECT * FROM savings_goals WHERE id = ?", (goal_id,)).fetchone()
        if not goal:
            raise ValueError(f"Savings goal not found: {goal_id}")

        conn.execute(
            "UPDATE savings_goals SET current_amount = current_amount + ? WHERE id = ?",
            (amount_paise, goal_id),
        )
        conn.execute(
            "UPDATE accounts SET balance = balance - ? WHERE id = ?",
            (amount_paise, account_id),
        )

        tx_id = f"TX-SAVE-{uuid.uuid4().hex[:6].upper()}"
        now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        candidate_tx = {
            "id": tx_id,
            "account_id": account_id,
            "date": now_str,
            "description": "Contribution to Savings Goal",
            "amount": -amount_paise,
            "category": "Savings & Investments",
            "type": "transfer",
            "status": "completed",
            "counterparty": "FinSphere Vault",
            "payment_method": "Direct Transfer",
        }
        flags = evaluate_pre_insert_flags(conn, account_id, candidate_tx)

        conn.execute(
            """INSERT INTO transactions
               (id, account_id, date, description, amount, category, type, status,
                counterparty, payment_method, is_suspicious, is_duplicate,
                approval_id, idempotency_key, reversal_of, created_at)
               VALUES (?, ?, ?, 'Contribution to Savings Goal', ?, 'Savings & Investments', 'transfer', 'completed',
                       'FinSphere Vault', 'Direct Transfer', ?, ?, NULL, ?, NULL, ?)""",
            (tx_id, account_id, now_str, -amount_paise, flags["is_suspicious"], flags["is_duplicate"], idempotency_key, datetime.now().isoformat()),
        )
        emit_post_insert_alerts(conn, account_id, candidate_tx, flags)

        log_audit(
            conn,
            actor=audit_actor,
            action="contribute_to_goal",
            entity="savings_goal",
            entity_id=goal_id,
            details={"account_id": account_id, "amount": amount_paise, "tx_id": tx_id},
        )
        save_idempotent_result(conn, idempotency_key, "personal.contribute_to_goal", tx_id)
        return tx_id


def get_personal_analytics(
    account_id: str = "ACC-PERS-01",
    actor: Optional[Actor] = None,
) -> Dict[str, Any]:
    """Computes total income, expenses, category breakdown, and net savings in paise."""
    txs = get_transactions(account_id, limit=500, actor=actor)

    total_income = sum(
        int(t["amount"])
        for t in txs
        if t["amount"] > 0 and t["status"] == "completed" and t["type"] not in ("opening", "reversal")
    )
    total_expense = sum(
        abs(int(t["amount"]))
        for t in txs
        if t["amount"] < 0 and t["status"] == "completed" and t["type"] not in ("opening", "reversal")
    )
    net_savings = total_income - total_expense

    category_map: Dict[str, int] = {}
    for t in txs:
        if t["amount"] < 0 and t["status"] == "completed" and t["type"] not in ("opening", "reversal"):
            cat = t["category"]
            category_map[cat] = category_map.get(cat, 0) + abs(int(t["amount"]))

    return {
        "total_income": total_income,
        "total_expense": total_expense,
        "net_savings": net_savings,
        "savings_rate_pct": round((net_savings / total_income * 100) if total_income > 0 else 0.0, 1),
        "category_spending": category_map,
    }
