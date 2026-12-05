"""
FinSphere AI - Unified Transaction Intelligence Pipeline
Runs duplicate, anomaly, and query-based budget checks inside the caller's
database transaction for ANY account type, creates deduplicated ai_alerts,
and handles duplicate Confirm/Dismiss and category correction workflows.
"""

from datetime import datetime
import sqlite3
from typing import Any, Dict, List, Optional, Union
import uuid

from finsphere.database.db import (
    get_idempotent_result,
    log_audit,
    save_idempotent_result,
    transaction,
)
from finsphere.exceptions import InsufficientFunds
from finsphere.modules.ai_engine import detect_anomalies, detect_duplicates
from finsphere.modules.auth import (
    Actor,
    actor_audit_str,
    require_access_to_account,
    require_role,
    resolve_service_actor,
)
from finsphere.money import fmt_inr


def upsert_alert(
    conn: sqlite3.Connection,
    account_id: str,
    alert_type: str,
    severity: str,
    title: str,
    message: str,
    related_id: str,
    created_at: Optional[str] = None,
) -> str:
    """
    Create an ai_alert deduplicated by (account_id, alert_type, related_id).
    If an active alert already exists for the same key (e.g., budget_overrun moving
    from 80% to 100%), update its severity/title/message in place instead of inserting a duplicate.
    """
    ts = created_at or datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    if related_id:
        existing = conn.execute(
            """SELECT id, status FROM ai_alerts
               WHERE account_id = ? AND alert_type = ? AND related_id = ?""",
            (account_id, alert_type, related_id),
        ).fetchone()
        if existing:
            if alert_type == "budget_overrun" and existing["status"] == "active":
                conn.execute(
                    "UPDATE ai_alerts SET severity = ?, title = ?, message = ? WHERE id = ?",
                    (severity, title, message, existing["id"]),
                )
            return existing["id"]

    alt_id = f"ALT-{uuid.uuid4().hex[:6].upper()}"
    conn.execute(
        """INSERT INTO ai_alerts (id, account_id, alert_type, severity, title, message, related_id, created_at, status)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'active')""",
        (alt_id, account_id, alert_type, severity, title, message, related_id, ts),
    )
    return alt_id


def compute_budget_spent(
    conn: sqlite3.Connection,
    account_id: str,
    category: str,
    month_year: str,
) -> int:
    """Compute spent amount (paise) dynamically from completed ledger transactions."""
    row = conn.execute(
        """SELECT COALESCE(-SUM(amount), 0) AS spent
           FROM transactions
           WHERE account_id = ?
             AND category = ?
             AND substr(date, 1, 7) = ?
             AND status = 'completed'
             AND type IN ('expense', 'reversal')""",
        (account_id, category, month_year),
    ).fetchone()
    return max(0, int(row["spent"])) if row else 0


def check_budget_and_alert(
    conn: sqlite3.Connection,
    account_id: str,
    category: str,
    month_year: str,
) -> Optional[str]:
    """Check dynamic budget utilization for any account and raise 80%/100% alerts."""
    budget = conn.execute(
        "SELECT * FROM budgets WHERE account_id = ? AND category = ? AND month_year = ?",
        (account_id, category, month_year),
    ).fetchone()
    if not budget or int(budget["allocated_amount"]) <= 0:
        return None

    allocated = int(budget["allocated_amount"])
    spent = compute_budget_spent(conn, account_id, category, month_year)
    pct = (spent / allocated) * 100.0

    if spent >= allocated:
        return upsert_alert(
            conn,
            account_id=account_id,
            alert_type="budget_overrun",
            severity="high",
            title=f"Budget Exceeded in {category}",
            message=(
                f"Spent {fmt_inr(spent)} on '{category}', reaching {pct:.0f}% "
                f"of your {fmt_inr(allocated)} monthly budget."
            ),
            related_id=budget["id"],
        )
    if spent >= (allocated * 0.80):
        return upsert_alert(
            conn,
            account_id=account_id,
            alert_type="budget_overrun",
            severity="medium",
            title=f"Budget Alert (80%+) in {category}",
            message=(
                f"Spent {fmt_inr(spent)} on '{category}' ({pct:.0f}% of your "
                f"{fmt_inr(allocated)} monthly budget)."
            ),
            related_id=budget["id"],
        )
    return None


def evaluate_pre_insert_flags(
    conn: sqlite3.Connection,
    account_id: str,
    candidate_tx: Dict[str, Any],
) -> Dict[str, Any]:
    """
    Evaluate duplicate and anomaly rules against existing account transactions
    before inserting candidate_tx so ledger rows are written once with final status/flags.
    """
    if int(candidate_tx["amount"]) >= 0 or candidate_tx.get("type") in ("opening", "reversal"):
        return {
            "is_duplicate": 0,
            "is_suspicious": 0,
            "dup_matches": [],
            "anomaly_match": None,
        }

    recent_rows = conn.execute(
        """SELECT * FROM transactions
           WHERE account_id = ? AND id != ?
           ORDER BY date DESC LIMIT 100""",
        (account_id, candidate_tx["id"]),
    ).fetchall()
    existing_txs = [dict(r) for r in recent_rows]

    dups = detect_duplicates(existing_txs + [candidate_tx], hours_window=48)
    dup_matches = [
        d for d in dups if d["duplicate_tx"]["id"] == candidate_tx["id"]
    ]

    anomalies = detect_anomalies(existing_txs + [candidate_tx])
    anomaly_match = next(
        (a for a in anomalies if a["transaction"]["id"] == candidate_tx["id"]),
        None,
    )

    return {
        "is_duplicate": 1 if dup_matches else 0,
        "is_suspicious": 1 if anomaly_match else 0,
        "dup_matches": dup_matches,
        "anomaly_match": anomaly_match,
    }


def emit_post_insert_alerts(
    conn: sqlite3.Connection,
    account_id: str,
    tx: Dict[str, Any],
    flags: Dict[str, Any],
) -> List[str]:
    """Emit deduplicated duplicate, suspicious_activity, and budget_overrun alerts."""
    alert_ids: List[str] = []

    if flags.get("dup_matches"):
        d = flags["dup_matches"][0]
        alt_id = upsert_alert(
            conn,
            account_id=account_id,
            alert_type="duplicate",
            severity="high",
            title="Duplicate Charge Flagged",
            message=d["reason"],
            related_id=tx["id"],
        )
        alert_ids.append(alt_id)

    if flags.get("anomaly_match"):
        a = flags["anomaly_match"]
        alt_id = upsert_alert(
            conn,
            account_id=account_id,
            alert_type="suspicious_activity",
            severity=a["severity"],
            title="Suspicious Transaction Detected",
            message=f"{tx['description']} ({fmt_inr(a['amount'])}): " + "; ".join(a["reasons"]),
            related_id=tx["id"],
        )
        alert_ids.append(alt_id)

    if tx.get("status") == "completed" and int(tx["amount"]) < 0:
        b_alt = check_budget_and_alert(conn, account_id, tx["category"], tx["date"][:7])
        if b_alt:
            alert_ids.append(b_alt)

    return alert_ids


def dismiss_duplicate(
    tx_id: str,
    idempotency_key: Optional[str] = None,
    actor: Optional[Union[Actor, str]] = None,
) -> Dict[str, Any]:
    """
    Dismiss a duplicate flag on a 'flagged' transaction, restoring it to 'completed',
    applying its balance effect (with overdraft check), and dismissing the alert.
    """
    act = resolve_service_actor(actor)
    require_role(act, "individual", "parent", "business_owner", "system")
    audit_actor = actor_audit_str(actor, act)
    with transaction() as conn:
        cached = get_idempotent_result(conn, idempotency_key, "pipeline.dismiss_duplicate")
        if cached is not None:
            return cached

        tx = conn.execute("SELECT * FROM transactions WHERE id = ?", (tx_id,)).fetchone()
        if not tx:
            raise ValueError(f"Transaction not found: {tx_id}")
        require_access_to_account(act, tx["account_id"])
        if tx["status"] != "flagged":
            raise ValueError(f"Transaction {tx_id} is not flagged (status={tx['status']!r})")

        amt = int(tx["amount"])
        acc = conn.execute("SELECT * FROM accounts WHERE id = ?", (tx["account_id"],)).fetchone()
        if not acc:
            raise ValueError(f"Account not found: {tx['account_id']}")

        if amt < 0 and acc["balance"] < abs(amt):
            raise InsufficientFunds(
                f"Insufficient balance in {tx['account_id']} to restore flagged transaction {tx_id}"
            )

        cur = conn.execute(
            "UPDATE transactions SET status = 'completed' WHERE id = ? AND status = 'flagged'",
            (tx_id,),
        )
        if cur.rowcount != 1:
            raise ValueError(f"Failed to restore flagged transaction {tx_id}")

        conn.execute(
            "UPDATE accounts SET balance = balance + ? WHERE id = ?",
            (amt, tx["account_id"]),
        )
        conn.execute(
            "UPDATE ai_alerts SET status = 'dismissed' WHERE related_id = ? AND alert_type = 'duplicate'",
            (tx_id,),
        )
        check_budget_and_alert(conn, tx["account_id"], tx["category"], tx["date"][:7])

        result = {"tx_id": tx_id, "status": "completed", "amount": amt}
        log_audit(
            conn,
            actor=audit_actor,
            action="dismiss_duplicate",
            entity="transaction",
            entity_id=tx_id,
            details=result,
        )
        save_idempotent_result(conn, idempotency_key, "pipeline.dismiss_duplicate", result)
        return result


def confirm_duplicate(
    tx_id: str,
    reason: str = "Confirmed duplicate charge",
    idempotency_key: Optional[str] = None,
    actor: Optional[Union[Actor, str]] = None,
) -> Dict[str, Any]:
    """
    Confirm a duplicate transaction and post an offsetting reversal row.
    Works for both newly flagged ('flagged') transactions and already completed duplicates.
    """
    act = resolve_service_actor(actor)
    require_role(act, "individual", "parent", "business_owner", "system")
    audit_actor = actor_audit_str(actor, act)
    with transaction() as conn:
        cached = get_idempotent_result(conn, idempotency_key, "pipeline.confirm_duplicate")
        if cached is not None:
            return cached

        tx = conn.execute("SELECT * FROM transactions WHERE id = ?", (tx_id,)).fetchone()
        if not tx:
            raise ValueError(f"Transaction not found: {tx_id}")
        require_access_to_account(act, tx["account_id"])
        if tx["status"] not in ("flagged", "completed"):
            raise ValueError(f"Cannot confirm duplicate in status {tx['status']!r}")

        existing_rev = conn.execute(
            "SELECT id FROM transactions WHERE reversal_of = ?", (tx_id,)
        ).fetchone()
        if existing_rev:
            raise ValueError(f"Transaction {tx_id} already reversed by {existing_rev['id']}")

        amt = int(tx["amount"])
        reversal_amt = -amt
        acc = conn.execute("SELECT * FROM accounts WHERE id = ?", (tx["account_id"],)).fetchone()
        if not acc:
            raise ValueError(f"Account not found: {tx['account_id']}")

        if tx["status"] == "flagged":
            # Settle flagged row and post offsetting reversal in same tx (net balance delta = 0)
            cur = conn.execute(
                "UPDATE transactions SET status = 'completed' WHERE id = ? AND status = 'flagged'",
                (tx_id,),
            )
            if cur.rowcount != 1:
                raise ValueError(f"Failed to settle flagged transaction {tx_id}")
        else:
            if reversal_amt < 0 and acc["balance"] < abs(reversal_amt):
                raise InsufficientFunds(
                    f"Insufficient balance in {tx['account_id']} to reverse {tx_id}"
                )
            conn.execute(
                "UPDATE accounts SET balance = balance + ? WHERE id = ?",
                (reversal_amt, tx["account_id"]),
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
                tx["account_id"],
                now_str,
                f"Duplicate Reversal ({reason}): {tx['description']}",
                reversal_amt,
                tx["category"],
                tx["counterparty"],
                tx["payment_method"],
                idempotency_key,
                tx_id,
                datetime.now().isoformat(),
            ),
        )

        conn.execute(
            "UPDATE ai_alerts SET status = 'resolved' WHERE related_id = ? AND alert_type = 'duplicate'",
            (tx_id,),
        )

        result = {
            "original_tx_id": tx_id,
            "reversal_tx_id": rev_id,
            "reversal_amount": reversal_amt,
        }
        log_audit(
            conn,
            actor=audit_actor,
            action="confirm_duplicate",
            entity="transaction",
            entity_id=rev_id,
            details=result,
        )
        save_idempotent_result(conn, idempotency_key, "pipeline.confirm_duplicate", result)
        return result


def correct_transaction_category(
    tx_id: str,
    new_category: str,
    learn_rule: bool = True,
    pattern: Optional[str] = None,
    idempotency_key: Optional[str] = None,
    actor: Optional[Union[Actor, str]] = None,
) -> Dict[str, Any]:
    """
    Corrects a completed transaction's category via reversal + re-posted row (ledger rows
    are never edited) and saves the merchant/keyword mapping into learned_rules.
    """
    act = resolve_service_actor(actor)
    require_role(act, "individual", "parent", "business_owner", "system")
    audit_actor = actor_audit_str(actor, act)
    if not new_category or not new_category.strip():
        raise ValueError("New category cannot be empty")
    clean_cat = new_category.strip()

    with transaction() as conn:
        cached = get_idempotent_result(conn, idempotency_key, "pipeline.correct_category")
        if cached is not None:
            return cached

        orig = conn.execute("SELECT * FROM transactions WHERE id = ?", (tx_id,)).fetchone()
        if not orig:
            raise ValueError(f"Transaction not found: {tx_id}")
        require_access_to_account(act, orig["account_id"])
        if orig["status"] != "completed":
            raise ValueError(f"Only completed transactions can be recategorized (status={orig['status']!r})")
        existing_rev = conn.execute(
            "SELECT id FROM transactions WHERE reversal_of = ?", (tx_id,)
        ).fetchone()
        if existing_rev:
            raise ValueError(f"Transaction {tx_id} has already been reversed by {existing_rev['id']}")

        now_iso = datetime.now().isoformat()
        now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        rev_id = f"TX-REV-{uuid.uuid4().hex[:8].upper()}"
        repost_id = f"TX-REC-{uuid.uuid4().hex[:8].upper()}"

        # Post offsetting reversal + corrected replacement (net balance delta = 0)
        conn.execute(
            """INSERT INTO transactions
               (id, account_id, date, description, amount, category, type, status,
                counterparty, payment_method, is_suspicious, is_duplicate,
                approval_id, idempotency_key, reversal_of, created_at)
               VALUES (?, ?, ?, ?, ?, ?, 'reversal', 'completed', ?, ?, 0, 0, NULL, NULL, ?, ?)""",
            (
                rev_id,
                orig["account_id"],
                orig["date"],
                f"Recategorize reversal: {orig['description']}",
                -int(orig["amount"]),
                orig["category"],
                orig["counterparty"],
                orig["payment_method"],
                tx_id,
                now_iso,
            ),
        )
        conn.execute(
            """INSERT INTO transactions
               (id, account_id, date, description, amount, category, type, status,
                counterparty, payment_method, is_suspicious, is_duplicate,
                approval_id, idempotency_key, reversal_of, created_at)
               VALUES (?, ?, ?, ?, ?, ?, ?, 'completed', ?, ?, ?, ?, NULL, ?, NULL, ?)""",
            (
                repost_id,
                orig["account_id"],
                orig["date"],
                orig["description"],
                int(orig["amount"]),
                clean_cat,
                orig["type"],
                orig["counterparty"],
                orig["payment_method"],
                orig["is_suspicious"],
                orig["is_duplicate"],
                idempotency_key,
                now_iso,
            ),
        )

        rule_id = None
        if learn_rule:
            rule_pat = (pattern or orig["counterparty"] or orig["description"]).strip().lower()
            if rule_pat:
                candidate_rule_id = f"RULE-{uuid.uuid4().hex[:6].upper()}"
                conn.execute(
                    """INSERT INTO learned_rules (id, pattern, category, match_type, created_at)
                       VALUES (?, ?, ?, 'merchant', ?)
                       ON CONFLICT(pattern)
                       DO UPDATE SET category = excluded.category""",
                    (candidate_rule_id, rule_pat, clean_cat, now_iso),
                )
                rule_id = conn.execute(
                    "SELECT id FROM learned_rules WHERE pattern = ?", (rule_pat,)
                ).fetchone()["id"]

        check_budget_and_alert(conn, orig["account_id"], clean_cat, orig["date"][:7])

        result = {
            "original_tx_id": tx_id,
            "reversal_tx_id": rev_id,
            "new_tx_id": repost_id,
            "new_category": clean_cat,
            "rule_id": rule_id,
            "updated_at": now_str,
        }
        log_audit(
            conn,
            actor=audit_actor,
            action="correct_transaction_category",
            entity="transaction",
            entity_id=repost_id,
            details=result,
        )
        save_idempotent_result(conn, idempotency_key, "pipeline.correct_category", result)
        return result
