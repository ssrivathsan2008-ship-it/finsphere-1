"""
FinSphere AI - Payment Reliability Layer
Implements:
- Payment state machine: initiated -> pending -> completed | failed -> reversed
- Failure simulation: timeout, crash_mid_write, duplicate_webhook
- Exponential backoff retry_failed() with max attempts and per-attempt auditing
- reconcile() verifying balance == SUM(completed ledger) and stuck pending thresholds
- Startup recovery for incomplete operations on app load
All monetary values are integer paise (1 INR = 100 paise).
"""

from datetime import datetime, timedelta
import sqlite3
from typing import Any, Dict, List, Optional, Set, Union
import uuid

from finsphere.database.db import (
    execute_query,
    get_idempotent_result,
    lock_accounts,
    log_audit,
    save_idempotent_result,
    transaction,
)
from finsphere.exceptions import InsufficientFunds, InvalidStateTransition
from finsphere.modules.auth import (
    Actor,
    actor_audit_str,
    get_accessible_account_ids,
    get_active_actor,
    require_access_to_account,
    require_role,
    resolve_service_actor,
)
from finsphere.modules.pipeline import upsert_alert
from finsphere.money import fmt_inr, to_paise

VALID_TRANSITIONS: Dict[str, Set[str]] = {
    "initiated": {"pending", "failed"},
    "pending": {"completed", "failed"},
    "failed": {"pending"},
    "completed": {"reversed"},
    "reversed": set(),
}


def get_payments(
    account_id: Optional[str] = None,
    limit: int = 100,
    actor: Optional[Actor] = None,
) -> List[Dict[str, Any]]:
    act = resolve_service_actor(actor)
    if account_id:
        require_access_to_account(act, account_id)
        return execute_query(
            "SELECT * FROM payments WHERE account_id = ? ORDER BY created_at DESC LIMIT ?",
            (account_id, limit),
        )
    if act.role == "system" or act.user_id.startswith("LEGACY-PIN"):
        return execute_query(
            "SELECT * FROM payments ORDER BY created_at DESC LIMIT ?",
            (limit,),
        )
    allowed = list(get_accessible_account_ids(act))
    if not allowed:
        return []
    placeholders = ", ".join(["?"] * len(allowed))
    return execute_query(
        f"SELECT * FROM payments WHERE account_id IN ({placeholders}) ORDER BY created_at DESC LIMIT ?",
        (*allowed, limit),
    )


def get_retry_audit_logs(limit: int = 50) -> List[Dict[str, Any]]:
    return execute_query(
        """SELECT * FROM audit_log
           WHERE entity = 'payment' OR action LIKE 'retry%' OR action LIKE 'simulate_failure%' OR action LIKE 'startup_recover%'
           ORDER BY ts DESC LIMIT ?""",
        (limit,),
    )


def _assert_transition(current_status: str, target_status: str) -> None:
    allowed = VALID_TRANSITIONS.get(current_status, set())
    if target_status not in allowed:
        raise InvalidStateTransition(
            f"Illegal payment state transition: '{current_status}' -> '{target_status}'"
        )


def initiate_payment(
    account_id: str,
    amount: int,
    description: str,
    category: str = "Operations",
    merchant: str = "Payment Gateway",
    payment_method: str = "UPI",
    max_attempts: int = 3,
    idempotency_key: Optional[str] = None,
    actor: Optional[Union[Actor, str]] = "system",
) -> Dict[str, Any]:
    """
    Create a payment and linked ledger transaction in 'initiated' state.
    Does NOT modify account balance (balance changes only on 'completed').
    """
    act = resolve_service_actor(actor)
    require_role(act, "individual", "parent", "business_owner", "system")
    require_access_to_account(act, account_id)
    audit_actor = actor_audit_str(actor, act)
    amount_paise = int(amount)
    if amount_paise == 0:
        raise ValueError("Payment amount cannot be zero")

    with transaction() as conn:
        cached = get_idempotent_result(conn, idempotency_key, "reliability.initiate_payment")
        if cached is not None:
            return cached

        acc = conn.execute("SELECT id FROM accounts WHERE id = ?", (account_id,)).fetchone()
        if not acc:
            raise ValueError(f"Account not found: {account_id}")

        pay_id = f"PAY-{uuid.uuid4().hex[:8].upper()}"
        tx_id = f"TX-PAY-{uuid.uuid4().hex[:8].upper()}"
        now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        now_iso = datetime.now().isoformat()
        tx_type = "expense" if amount_paise < 0 else "income"

        conn.execute(
            """INSERT INTO transactions
               (id, account_id, date, description, amount, category, type, status,
                counterparty, merchant, payment_method, is_suspicious, is_duplicate,
                approval_id, payment_id, idempotency_key, reversal_of, created_at)
               VALUES (?, ?, ?, ?, ?, ?, ?, 'initiated', ?, ?, ?, 0, 0, NULL, ?, ?, NULL, ?)""",
            (
                tx_id,
                account_id,
                now_str,
                description,
                amount_paise,
                category,
                tx_type,
                merchant,
                merchant,
                payment_method,
                pay_id,
                idempotency_key,
                now_iso,
            ),
        )
        conn.execute(
            """INSERT INTO payments
               (id, account_id, tx_id, amount, description, category, merchant, payment_method,
                status, failure_mode, error_message, attempt_count, max_attempts, next_retry_at,
                idempotency_key, created_at, updated_at)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'initiated', NULL, '', 0, ?, NULL, ?, ?, ?)""",
            (
                pay_id,
                account_id,
                tx_id,
                amount_paise,
                description,
                category,
                merchant,
                payment_method,
                int(max_attempts),
                idempotency_key,
                now_str,
                now_iso,
            ),
        )

        result = {
            "id": pay_id,
            "tx_id": tx_id,
            "account_id": account_id,
            "amount": amount_paise,
            "status": "initiated",
        }
        log_audit(
            conn,
            actor=audit_actor,
            action="payment_initiated",
            entity="payment",
            entity_id=pay_id,
            details=result,
        )
        save_idempotent_result(conn, idempotency_key, "reliability.initiate_payment", result)
        return result


def _transition_in_conn(
    conn: sqlite3.Connection,
    payment_id: str,
    target_status: str,
    error_message: str = "",
    failure_mode: Optional[str] = None,
    next_retry_at: Optional[str] = None,
    actor: str = "system",
) -> Dict[str, Any]:
    pay = conn.execute("SELECT * FROM payments WHERE id = ?", (payment_id,)).fetchone()
    if not pay:
        raise ValueError(f"Payment not found: {payment_id}")

    current = pay["status"]
    _assert_transition(current, target_status)

    now_iso = datetime.now().isoformat()
    now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    amount_paise = int(pay["amount"])
    tx_id = pay["tx_id"]

    if target_status == "completed":
        locked = lock_accounts(conn, [pay["account_id"]])
        acc = locked[0] if locked else None
        if not acc:
            raise ValueError(f"Account not found: {pay['account_id']}")
        if amount_paise < 0 and int(acc["balance"]) < abs(amount_paise):
            raise InsufficientFunds(
                f"Insufficient balance in {pay['account_id']}: balance={acc['balance']} paise, required={abs(amount_paise)} paise"
            )
        conn.execute(
            "UPDATE accounts SET balance = balance + ? WHERE id = ?",
            (amount_paise, pay["account_id"]),
        )
        if tx_id:
            conn.execute(
                "UPDATE transactions SET status = 'completed' WHERE id = ? AND status = 'pending'",
                (tx_id,),
            )
        conn.execute(
            """UPDATE payments
               SET status = 'completed', error_message = '', next_retry_at = NULL, updated_at = ?
               WHERE id = ? AND status = ?""",
            (now_iso, payment_id, current),
        )
    elif target_status == "reversed":
        # Post offsetting reversal row while keeping original completed ledger row untouched
        locked = lock_accounts(conn, [pay["account_id"]])
        acc = locked[0] if locked else None
        if not acc:
            raise ValueError(f"Account not found: {pay['account_id']}")
        rev_amount = -amount_paise
        if rev_amount < 0 and int(acc["balance"]) < abs(rev_amount):
            raise InsufficientFunds(
                f"Insufficient balance in {pay['account_id']} to reverse payment {payment_id}"
            )

        existing_rev = (
            conn.execute("SELECT id FROM transactions WHERE reversal_of = ?", (tx_id,)).fetchone()
            if tx_id
            else None
        )
        if existing_rev:
            raise InvalidStateTransition(f"Payment {payment_id} already has a reversal row")

        rev_id = f"TX-REV-{uuid.uuid4().hex[:8].upper()}"
        conn.execute(
            """INSERT INTO transactions
               (id, account_id, date, description, amount, category, type, status,
                counterparty, merchant, payment_method, is_suspicious, is_duplicate,
                approval_id, payment_id, idempotency_key, reversal_of, created_at)
               VALUES (?, ?, ?, ?, ?, ?, 'reversal', 'completed', ?, ?, ?, 0, 0, NULL, ?, NULL, ?, ?)""",
            (
                rev_id,
                pay["account_id"],
                now_str,
                f"Payment Reversal: {pay['description']}",
                rev_amount,
                pay["category"],
                pay["merchant"],
                pay["merchant"],
                pay["payment_method"],
                payment_id,
                tx_id,
                now_iso,
            ),
        )
        conn.execute(
            "UPDATE accounts SET balance = balance + ? WHERE id = ?",
            (rev_amount, pay["account_id"]),
        )
        conn.execute(
            "UPDATE payments SET status = 'reversed', error_message = ?, updated_at = ? WHERE id = ? AND status = 'completed'",
            (error_message, now_iso, payment_id),
        )
    else:
        # pending or failed
        if tx_id:
            conn.execute(
                "UPDATE transactions SET status = ? WHERE id = ?",
                (target_status, tx_id),
            )
        conn.execute(
            """UPDATE payments
               SET status = ?, failure_mode = COALESCE(?, failure_mode), error_message = ?,
                   next_retry_at = ?, updated_at = ?
               WHERE id = ? AND status = ?""",
            (target_status, failure_mode, error_message, next_retry_at, now_iso, payment_id, current),
        )

    log_audit(
        conn,
        actor=actor,
        action=f"payment_{target_status}",
        entity="payment",
        entity_id=payment_id,
        details={
            "from_status": current,
            "to_status": target_status,
            "tx_id": tx_id,
            "amount": amount_paise,
            "failure_mode": failure_mode,
            "error_message": error_message,
        },
    )
    return {
        "id": payment_id,
        "tx_id": tx_id,
        "account_id": pay["account_id"],
        "amount": amount_paise,
        "status": target_status,
    }


def transition_payment(
    payment_id: str,
    target_status: str,
    error_message: str = "",
    failure_mode: Optional[str] = None,
    next_retry_at: Optional[str] = None,
    actor: Optional[Union[Actor, str]] = "system",
) -> Dict[str, Any]:
    """Execute one legal payment state machine transition inside an atomic transaction."""
    act = resolve_service_actor(actor)
    audit_actor = actor_audit_str(actor, act)
    with transaction() as conn:
        pay = conn.execute("SELECT account_id FROM payments WHERE id = ?", (payment_id,)).fetchone()
        if pay:
            require_access_to_account(act, pay["account_id"])
        return _transition_in_conn(
            conn,
            payment_id=payment_id,
            target_status=target_status,
            error_message=error_message,
            failure_mode=failure_mode,
            next_retry_at=next_retry_at,
            actor=audit_actor,
        )


def process_payment(
    account_id: str,
    amount: int,
    description: str,
    category: str = "Operations",
    merchant: str = "Payment Gateway",
    payment_method: str = "UPI",
    idempotency_key: Optional[str] = None,
    actor: str = "system",
) -> Dict[str, Any]:
    """Full happy-path payment execution: initiated -> pending -> completed (idempotent)."""
    with transaction() as conn:
        cached = get_idempotent_result(conn, idempotency_key, "reliability.process_payment")
        if cached is not None:
            return cached

    init_res = initiate_payment(
        account_id=account_id,
        amount=amount,
        description=description,
        category=category,
        merchant=merchant,
        payment_method=payment_method,
        idempotency_key=f"{idempotency_key}:init" if idempotency_key else None,
        actor=actor,
    )
    pay_id = init_res["id"]

    with transaction() as conn:
        cached = get_idempotent_result(conn, idempotency_key, "reliability.process_payment")
        if cached is not None:
            return cached
        _transition_in_conn(conn, pay_id, "pending", actor=actor)
        done = _transition_in_conn(conn, pay_id, "completed", actor=actor)
        save_idempotent_result(conn, idempotency_key, "reliability.process_payment", done)
        return done


def simulate_failure(
    mode: str,
    account_id: str = "ACC-BIZ-01",
    amount: Optional[int] = None,
    description: Optional[str] = None,
    idempotency_key: Optional[str] = None,
    actor: Optional[Union[Actor, str]] = "simulator",
) -> Dict[str, Any]:
    """
    Simulate payment failures safely while preserving ledger consistency:
    - 'timeout': initiated -> pending -> failed (scheduled for exponential-backoff retry)
    - 'crash_mid_write': attempts balance debit & throws mid-transaction (atomic rollback),
      then marks payment initiated -> failed for recovery
    - 'duplicate_webhook': delivers identical webhook twice with same idempotency_key,
      resulting in exactly one completed transaction
    """
    act = resolve_service_actor(actor)
    require_role(act, "individual", "parent", "business_owner", "system")
    require_access_to_account(act, account_id)
    audit_actor = actor_audit_str(actor, act)
    amt = int(amount) if amount is not None else -to_paise(1250)
    if mode not in ("timeout", "crash_mid_write", "duplicate_webhook"):
        raise ValueError(f"Unsupported failure simulation mode: {mode!r}")

    if mode == "timeout":
        desc = description or "Simulated Gateway Timeout Payment"
        init_res = initiate_payment(
            account_id=account_id,
            amount=amt,
            description=desc,
            merchant="Gateway Sandbox",
            idempotency_key=f"{idempotency_key}:init" if idempotency_key else None,
            actor=actor,
        )
        pay_id = init_res["id"]
        next_retry = (datetime.now() + timedelta(seconds=2)).isoformat()
        with transaction() as conn:
            _transition_in_conn(conn, pay_id, "pending", actor=actor)
            failed = _transition_in_conn(
                conn,
                pay_id,
                "failed",
                error_message="Simulated upstream gateway timeout (504)",
                failure_mode="timeout",
                next_retry_at=next_retry,
                actor=actor,
            )
            log_audit(
                conn,
                actor=actor,
                action="simulate_failure_timeout",
                entity="payment",
                entity_id=pay_id,
                details={"mode": "timeout", "tx_id": failed["tx_id"]},
            )
        return {
            "mode": "timeout",
            "payment_id": pay_id,
            "tx_id": failed["tx_id"],
            "status": "failed",
            "balance_unchanged": True,
        }

    if mode == "crash_mid_write":
        desc = description or "Simulated Mid-Write Crash Payment"
        init_res = initiate_payment(
            account_id=account_id,
            amount=amt,
            description=desc,
            merchant="Gateway Sandbox",
            idempotency_key=f"{idempotency_key}:init" if idempotency_key else None,
            actor=actor,
        )
        pay_id = init_res["id"]
        tx_id = init_res["tx_id"]

        # Attempt partial debit + completion inside db.transaction(), then crash before COMMIT
        crashed = False
        try:
            with transaction() as conn:
                conn.execute(
                    "UPDATE accounts SET balance = balance + ? WHERE id = ?",
                    (amt, account_id),
                )
                conn.execute(
                    "UPDATE transactions SET status = 'completed' WHERE id = ?",
                    (tx_id,),
                )
                raise RuntimeError("Simulated process crash mid-write")
        except RuntimeError:
            crashed = True

        # Safely transition initiated -> failed after rollback
        next_retry = (datetime.now() + timedelta(seconds=2)).isoformat()
        with transaction() as conn:
            failed = _transition_in_conn(
                conn,
                pay_id,
                "failed",
                error_message="Simulated crash mid-write; atomic rollback preserved ledger",
                failure_mode="crash_mid_write",
                next_retry_at=next_retry,
                actor=actor,
            )
            log_audit(
                conn,
                actor=actor,
                action="simulate_failure_crash_mid_write",
                entity="payment",
                entity_id=pay_id,
                details={"mode": "crash_mid_write", "rolled_back": crashed, "tx_id": tx_id},
            )
        return {
            "mode": "crash_mid_write",
            "payment_id": pay_id,
            "tx_id": tx_id,
            "status": "failed",
            "rolled_back": crashed,
            "balance_unchanged": True,
        }

    # mode == "duplicate_webhook"
    webhook_key = idempotency_key or f"wh-{uuid.uuid4().hex[:10]}"
    desc = description or "Webhook Settlement (Duplicate Delivery Test)"
    res1 = process_payment(
        account_id=account_id,
        amount=amt,
        description=desc,
        merchant="Webhook Processor",
        idempotency_key=webhook_key,
        actor=actor,
    )
    res2 = process_payment(
        account_id=account_id,
        amount=amt,
        description=desc,
        merchant="Webhook Processor",
        idempotency_key=webhook_key,
        actor=actor,
    )
    with transaction() as conn:
        log_audit(
            conn,
            actor=actor,
            action="simulate_failure_duplicate_webhook",
            entity="payment",
            entity_id=res1["id"],
            details={"idempotency_key": webhook_key, "tx_id": res1["tx_id"], "replayed_match": res1 == res2},
        )
    return {
        "mode": "duplicate_webhook",
        "payment_id": res1["id"],
        "tx_id": res1["tx_id"],
        "status": res1["status"],
        "deliveries": 2,
        "idempotent_match": res1 == res2,
    }


def retry_failed(
    payment_id: Optional[str] = None,
    force_ready: bool = False,
    base_delay_seconds: float = 2.0,
    now_dt: Optional[datetime] = None,
    simulate_transient_error: bool = False,
    actor: Optional[Union[Actor, str]] = "retry_worker",
) -> Dict[str, Any]:
    """
    Retries failed payments with exponential backoff and max_attempts enforcement.
    Every attempt is recorded in audit_log.
    """
    act = resolve_service_actor(actor) if isinstance(actor, Actor) or get_active_actor() is not None else None
    audit_actor = actor_audit_str(actor, act)
    ref = now_dt or datetime.now()
    ref_iso = ref.isoformat()

    if payment_id:
        candidates = execute_query(
            "SELECT * FROM payments WHERE id = ? AND status = 'failed'",
            (payment_id,),
        )
        if act is not None and candidates:
            require_access_to_account(act, candidates[0]["account_id"])
    else:
        candidates = execute_query(
            "SELECT * FROM payments WHERE status = 'failed' ORDER BY created_at ASC"
        )
        if act is not None and act.role != "system":
            allowed = set(get_accessible_account_ids(act))
            candidates = [c for c in candidates if c["account_id"] in allowed]

    summary: Dict[str, Any] = {
        "retried": [],
        "succeeded": [],
        "failed": [],
        "skipped": [],
    }

    for pay in candidates:
        pid = pay["id"]
        attempts = int(pay["attempt_count"])
        max_attempts = int(pay["max_attempts"])

        if attempts >= max_attempts:
            with transaction() as conn:
                log_audit(
                    conn,
                    actor=audit_actor,
                    action="retry_exhausted",
                    entity="payment",
                    entity_id=pid,
                    details={"attempt_count": attempts, "max_attempts": max_attempts},
                )
            summary["skipped"].append({"id": pid, "reason": "max_attempts_reached"})
            continue

        if not force_ready and pay["next_retry_at"] and pay["next_retry_at"] > ref_iso:
            summary["skipped"].append({"id": pid, "reason": "backoff_not_elapsed", "next_retry_at": pay["next_retry_at"]})
            continue

        new_attempt = attempts + 1
        backoff_seconds = base_delay_seconds * (2 ** attempts)
        next_retry_iso = (ref + timedelta(seconds=backoff_seconds)).isoformat()
        summary["retried"].append(pid)

        with transaction() as conn:
            cur_pay = conn.execute("SELECT * FROM payments WHERE id = ? AND status = 'failed'", (pid,)).fetchone()
            if not cur_pay:
                continue

            conn.execute(
                "UPDATE payments SET attempt_count = ? WHERE id = ?",
                (new_attempt, pid),
            )
            log_audit(
                conn,
                actor=audit_actor,
                action="retry_attempt",
                entity="payment",
                entity_id=pid,
                details={"attempt": new_attempt, "max_attempts": max_attempts, "backoff_seconds": backoff_seconds},
            )

            _transition_in_conn(conn, pid, "pending", actor=audit_actor)

            if simulate_transient_error:
                _transition_in_conn(
                    conn,
                    pid,
                    "failed",
                    error_message=f"Retry attempt {new_attempt} failed (transient error)",
                    next_retry_at=next_retry_iso,
                    actor=audit_actor,
                )
                conn.execute(
                    """INSERT INTO payment_attempts (id, payment_id, attempt_number, status, error_message, attempted_at)
                       VALUES (?, ?, ?, 'failed', ?, ?)""",
                    (f"ATT-{uuid.uuid4().hex[:8].upper()}", pid, new_attempt, f"Retry attempt {new_attempt} failed (transient error)", ref_iso),
                )
                summary["failed"].append({"id": pid, "attempt": new_attempt, "next_retry_at": next_retry_iso})
                continue

            try:
                _transition_in_conn(conn, pid, "completed", actor=audit_actor)
                conn.execute(
                    """INSERT INTO payment_attempts (id, payment_id, attempt_number, status, error_message, attempted_at)
                       VALUES (?, ?, ?, 'completed', '', ?)""",
                    (f"ATT-{uuid.uuid4().hex[:8].upper()}", pid, new_attempt, ref_iso),
                )
                log_audit(
                    conn,
                    actor=audit_actor,
                    action="retry_succeeded",
                    entity="payment",
                    entity_id=pid,
                    details={"attempt": new_attempt},
                )
                summary["succeeded"].append(pid)
            except InsufficientFunds as exc:
                _transition_in_conn(
                    conn,
                    pid,
                    "failed",
                    error_message=str(exc),
                    next_retry_at=next_retry_iso,
                    actor=audit_actor,
                )
                conn.execute(
                    """INSERT INTO payment_attempts (id, payment_id, attempt_number, status, error_message, attempted_at)
                       VALUES (?, ?, ?, 'failed', ?, ?)""",
                    (f"ATT-{uuid.uuid4().hex[:8].upper()}", pid, new_attempt, str(exc), ref_iso),
                )
                log_audit(
                    conn,
                    actor=audit_actor,
                    action="retry_failed",
                    entity="payment",
                    entity_id=pid,
                    details={"attempt": new_attempt, "error": str(exc), "next_retry_at": next_retry_iso},
                )
                summary["failed"].append({"id": pid, "attempt": new_attempt, "error": str(exc)})

    return summary


def reconcile(
    pending_threshold_minutes: int = 30,
    now_dt: Optional[datetime] = None,
) -> Dict[str, Any]:
    """
    Verify for every account that balance == SUM(completed ledger rows),
    and verify no transaction is stuck in 'pending'/'initiated' beyond threshold.
    Creates a critical ai_alert on any mismatch or stuck transaction.
    """
    ref = now_dt or datetime.now()
    cutoff_str = (ref - timedelta(minutes=pending_threshold_minutes)).strftime("%Y-%m-%d %H:%M:%S")
    mismatches: List[Dict[str, Any]] = []
    stuck_pending: List[Dict[str, Any]] = []

    with transaction() as conn:
        accounts = conn.execute("SELECT * FROM accounts ORDER BY id ASC").fetchall()
        for acc in accounts:
            ledger_sum = int(
                conn.execute(
                    "SELECT COALESCE(SUM(amount), 0) AS s FROM transactions WHERE account_id = ? AND status = 'completed'",
                    (acc["id"],),
                ).fetchone()["s"]
            )
            acc_bal = int(acc["balance"])
            if acc_bal != ledger_sum:
                delta = acc_bal - ledger_sum
                mismatch = {
                    "account_id": acc["id"],
                    "account_name": acc["name"],
                    "account_balance": acc_bal,
                    "ledger_sum": ledger_sum,
                    "delta": delta,
                }
                mismatches.append(mismatch)
                upsert_alert(
                    conn,
                    account_id=acc["id"],
                    alert_type="reconciliation_mismatch",
                    severity="critical",
                    title="Ledger Reconciliation Mismatch",
                    message=(
                        f"Account {acc['name']} balance ({fmt_inr(acc_bal)}) does not match "
                        f"completed ledger sum ({fmt_inr(ledger_sum)})."
                    ),
                    related_id=f"RECON-{acc['id']}",
                )

        stuck_rows = conn.execute(
            """SELECT * FROM transactions
               WHERE status IN ('pending', 'initiated') AND date <= ?""",
            (cutoff_str,),
        ).fetchall()
        for tx in stuck_rows:
            stuck_pending.append({
                "tx_id": tx["id"],
                "account_id": tx["account_id"],
                "status": tx["status"],
                "date": tx["date"],
                "amount": int(tx["amount"]),
            })
            upsert_alert(
                conn,
                account_id=tx["account_id"],
                alert_type="stuck_pending_transaction",
                severity="critical",
                title="Stuck Pending Transaction",
                message=f"Transaction {tx['id']} ({tx['description']}) has been stuck in '{tx['status']}' since {tx['date']}.",
                related_id=tx["id"],
            )

        if mismatches or stuck_pending:
            log_audit(
                conn,
                actor="reconciler",
                action="reconcile_issues_found",
                entity="database",
                entity_id="reconcile",
                details={"mismatch_count": len(mismatches), "stuck_pending_count": len(stuck_pending)},
            )

    return {
        "checked_at": ref.isoformat(),
        "accounts_checked": len(accounts),
        "mismatch_count": len(mismatches),
        "mismatches": mismatches,
        "stuck_pending_count": len(stuck_pending),
        "stuck_pending": stuck_pending,
        "healthy": len(mismatches) == 0 and len(stuck_pending) == 0,
    }


def recover_incomplete_operations(
    stale_minutes: int = 30,
    now_dt: Optional[datetime] = None,
) -> Dict[str, Any]:
    """
    Startup recovery job: detects incomplete 'initiated' payments (and stale 'pending'
    payments/transactions beyond stale_minutes) and safely transitions them to 'failed'
    without corrupting balances.
    """
    ref = now_dt or datetime.now()
    cutoff_str = (ref - timedelta(minutes=stale_minutes)).strftime("%Y-%m-%d %H:%M:%S")
    next_retry = (ref + timedelta(seconds=2)).isoformat()
    recovered_initiated: List[str] = []
    recovered_pending: List[str] = []

    with transaction() as conn:
        # Any 'initiated' payment left over from an interrupted process is incomplete
        incomplete_init = conn.execute(
            "SELECT * FROM payments WHERE status = 'initiated'"
        ).fetchall()
        for pay in incomplete_init:
            _transition_in_conn(
                conn,
                pay["id"],
                "failed",
                error_message="Recovered incomplete initiation on startup",
                failure_mode="startup_recovery",
                next_retry_at=next_retry,
                actor="startup_recovery",
            )
            log_audit(
                conn,
                actor="startup_recovery",
                action="startup_recover_initiated",
                entity="payment",
                entity_id=pay["id"],
                details={"tx_id": pay["tx_id"]},
            )
            recovered_initiated.append(pay["id"])

        stale_pending = conn.execute(
            "SELECT * FROM payments WHERE status = 'pending' AND created_at <= ?",
            (cutoff_str,),
        ).fetchall()
        for pay in stale_pending:
            _transition_in_conn(
                conn,
                pay["id"],
                "failed",
                error_message="Stale pending payment timed out during startup recovery",
                failure_mode="startup_recovery_timeout",
                next_retry_at=next_retry,
                actor="startup_recovery",
            )
            log_audit(
                conn,
                actor="startup_recovery",
                action="startup_recover_pending",
                entity="payment",
                entity_id=pay["id"],
                details={"tx_id": pay["tx_id"]},
            )
            recovered_pending.append(pay["id"])

        # Also recover any orphan incomplete transactions without a payments record
        orphan_txs = conn.execute(
            """SELECT * FROM transactions
               WHERE payment_id IS NULL
                 AND (status = 'initiated' OR (status = 'pending' AND date <= ?))""",
            (cutoff_str,),
        ).fetchall()
        for tx in orphan_txs:
            conn.execute(
                "UPDATE transactions SET status = 'failed' WHERE id = ?",
                (tx["id"],),
            )
            log_audit(
                conn,
                actor="startup_recovery",
                action="startup_recover_orphan_tx",
                entity="transaction",
                entity_id=tx["id"],
                details={"previous_status": tx["status"]},
            )
            recovered_pending.append(tx["id"])

    recon = reconcile(pending_threshold_minutes=stale_minutes, now_dt=ref)
    return {
        "recovered_initiated": recovered_initiated,
        "recovered_pending": recovered_pending,
        "reconciliation": recon,
    }
