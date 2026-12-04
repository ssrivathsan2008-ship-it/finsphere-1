"""
Phase 4 Reliability Layer Acceptance Tests:
- Payment state machine (initiated -> pending -> completed | failed -> reversed)
  and illegal transition rejection; balance changes only on completed
- Failure modes: timeout, crash_mid_write, duplicate_webhook (exactly 1 tx)
- retry_failed() with exponential backoff, max attempts, and audited attempts
- reconcile() verifies 0 mismatches after all flows and flags a deliberately corrupted balance
- Startup recovery safely resolves incomplete operations on load
"""

from datetime import datetime, timedelta
import pytest

from finsphere.database.db import execute_query, transaction
from finsphere.exceptions import InvalidStateTransition
from finsphere.modules.reliability import (
    initiate_payment,
    process_payment,
    reconcile,
    recover_incomplete_operations,
    retry_failed,
    simulate_failure,
    transition_payment,
)
from finsphere.money import to_paise


def test_payment_state_machine_and_illegal_transitions():
    bal_before = execute_query("SELECT balance FROM accounts WHERE id = 'ACC-BIZ-01'")[0]["balance"]

    # initiated -> balance unchanged
    p = initiate_payment("ACC-BIZ-01", -to_paise(1000), "Cloud Invoice", merchant="AWS")
    assert p["status"] == "initiated"
    assert execute_query("SELECT balance FROM accounts WHERE id = 'ACC-BIZ-01'")[0]["balance"] == bal_before

    # Illegal: initiated -> completed directly (must go through pending)
    with pytest.raises(InvalidStateTransition):
        transition_payment(p["id"], "completed")
    # Illegal: initiated -> reversed
    with pytest.raises(InvalidStateTransition):
        transition_payment(p["id"], "reversed")

    # initiated -> pending -> balance STILL unchanged
    p_pend = transition_payment(p["id"], "pending")
    assert p_pend["status"] == "pending"
    assert execute_query("SELECT balance FROM accounts WHERE id = 'ACC-BIZ-01'")[0]["balance"] == bal_before

    # Illegal: pending -> initiated
    with pytest.raises(InvalidStateTransition):
        transition_payment(p["id"], "initiated")

    # pending -> completed -> balance changes now!
    p_done = transition_payment(p["id"], "completed")
    assert p_done["status"] == "completed"
    bal_after_complete = execute_query("SELECT balance FROM accounts WHERE id = 'ACC-BIZ-01'")[0]["balance"]
    assert bal_after_complete == bal_before - to_paise(1000)

    # Illegal: completed -> pending, completed -> failed
    with pytest.raises(InvalidStateTransition):
        transition_payment(p["id"], "pending")
    with pytest.raises(InvalidStateTransition):
        transition_payment(p["id"], "failed")

    # Legal: completed -> reversed (posts reversal row and restores balance)
    p_rev = transition_payment(p["id"], "reversed", error_message="Customer refund")
    assert p_rev["status"] == "reversed"
    assert execute_query("SELECT balance FROM accounts WHERE id = 'ACC-BIZ-01'")[0]["balance"] == bal_before
    rev_rows = execute_query("SELECT * FROM transactions WHERE reversal_of = ?", (p["tx_id"],))
    assert len(rev_rows) == 1

    # Illegal: reversed -> completed
    with pytest.raises(InvalidStateTransition):
        transition_payment(p["id"], "completed")

    report = reconcile()
    assert report["healthy"] is True
    assert report["mismatch_count"] == 0


def test_simulate_failure_modes_and_duplicate_webhook():
    bal_before = execute_query("SELECT balance FROM accounts WHERE id = 'ACC-BIZ-01'")[0]["balance"]

    # 1. timeout
    res_timeout = simulate_failure("timeout", account_id="ACC-BIZ-01", amount=-to_paise(500))
    assert res_timeout["status"] == "failed"
    assert execute_query("SELECT balance FROM accounts WHERE id = 'ACC-BIZ-01'")[0]["balance"] == bal_before
    assert reconcile()["mismatch_count"] == 0

    # 2. crash_mid_write (atomic rollback leaves balance unchanged)
    res_crash = simulate_failure("crash_mid_write", account_id="ACC-BIZ-01", amount=-to_paise(750))
    assert res_crash["status"] == "failed"
    assert res_crash["rolled_back"] is True
    assert execute_query("SELECT balance FROM accounts WHERE id = 'ACC-BIZ-01'")[0]["balance"] == bal_before
    assert reconcile()["mismatch_count"] == 0

    # 3. duplicate_webhook creates exactly ONE transaction and debits ONCE
    wh_key = "wh-test-dedupe-001"
    res_wh = simulate_failure(
        "duplicate_webhook",
        account_id="ACC-BIZ-01",
        amount=-to_paise(1000),
        idempotency_key=wh_key,
    )
    assert res_wh["idempotent_match"] is True
    wh_txs = execute_query("SELECT * FROM transactions WHERE id = ?", (res_wh["tx_id"],))
    assert len(wh_txs) == 1
    assert wh_txs[0]["status"] == "completed"
    bal_after_wh = execute_query("SELECT balance FROM accounts WHERE id = 'ACC-BIZ-01'")[0]["balance"]
    assert bal_after_wh == bal_before - to_paise(1000)

    report = reconcile()
    assert report["healthy"] is True
    assert report["mismatch_count"] == 0


def test_retry_failed_exponential_backoff_max_attempts_and_audits():
    res = simulate_failure("timeout", account_id="ACC-BIZ-01", amount=-to_paise(600))
    pay_id = res["payment_id"]

    # Before backoff elapses, retry_failed() skips without force_ready
    skip_summary = retry_failed(payment_id=pay_id, force_ready=False, now_dt=datetime.now())
    assert any(s["id"] == pay_id and s["reason"] == "backoff_not_elapsed" for s in skip_summary["skipped"])

    # Simulate 2 transient failures to verify exponential backoff (2s, then 4s) and audit entries
    t0 = datetime.now() + timedelta(seconds=10)
    r1 = retry_failed(payment_id=pay_id, base_delay_seconds=2.0, now_dt=t0, simulate_transient_error=True)
    assert pay_id in r1["retried"]
    p1 = execute_query("SELECT * FROM payments WHERE id = ?", (pay_id,))[0]
    assert p1["attempt_count"] == 1
    assert p1["status"] == "failed"

    # Attempt 2 (requires backoff >= 2s elapsed; check +3s)
    t1 = t0 + timedelta(seconds=3)
    r2 = retry_failed(payment_id=pay_id, base_delay_seconds=2.0, now_dt=t1, simulate_transient_error=True)
    assert pay_id in r2["retried"]
    p2 = execute_query("SELECT * FROM payments WHERE id = ?", (pay_id,))[0]
    assert p2["attempt_count"] == 2

    # Backoff after attempt 2 is 2 * 2^1 = 4s -> +2s must skip, +5s succeeds!
    r_too_soon = retry_failed(payment_id=pay_id, base_delay_seconds=2.0, now_dt=t1 + timedelta(seconds=2))
    assert any(s["id"] == pay_id and s["reason"] == "backoff_not_elapsed" for s in r_too_soon["skipped"])

    # Attempt 3 succeeds (3rd and final allowed attempt)
    r3 = retry_failed(payment_id=pay_id, base_delay_seconds=2.0, now_dt=t1 + timedelta(seconds=5))
    assert pay_id in r3["succeeded"]
    p3 = execute_query("SELECT * FROM payments WHERE id = ?", (pay_id,))[0]
    assert p3["status"] == "completed"
    assert p3["attempt_count"] == 3

    # Verify each retry attempt was audited
    retry_audits = execute_query(
        "SELECT * FROM audit_log WHERE entity_id = ? AND action = 'retry_attempt'",
        (pay_id,),
    )
    assert len(retry_audits) == 3

    # Also verify max_attempts enforcement when all 3 attempts fail
    res2 = simulate_failure("timeout", account_id="ACC-BIZ-01", amount=-to_paise(200))
    pid2 = res2["payment_id"]
    for _ in range(3):
        retry_failed(payment_id=pid2, force_ready=True, simulate_transient_error=True)
    r_exhaust = retry_failed(payment_id=pid2, force_ready=True)
    assert any(s["id"] == pid2 and s["reason"] == "max_attempts_reached" for s in r_exhaust["skipped"])
    assert reconcile()["healthy"] is True


def test_reconcile_flags_deliberately_corrupted_balance_and_stuck_pending():
    # Clean state first
    clean_report = reconcile()
    assert clean_report["healthy"] is True
    assert clean_report["mismatch_count"] == 0

    # Deliberately corrupt ACC-PERS-01 balance directly in SQLite
    with transaction() as conn:
        conn.execute("UPDATE accounts SET balance = balance + 99900 WHERE id = 'ACC-PERS-01'")

    bad_report = reconcile()
    assert bad_report["healthy"] is False
    assert bad_report["mismatch_count"] == 1
    assert bad_report["mismatches"][0]["account_id"] == "ACC-PERS-01"
    assert bad_report["mismatches"][0]["delta"] == 99900

    alerts = execute_query(
        "SELECT * FROM ai_alerts WHERE account_id = 'ACC-PERS-01' AND alert_type = 'reconciliation_mismatch' AND severity = 'critical'"
    )
    assert len(alerts) == 1

    # Restore balance and test stuck pending + startup recovery
    with transaction() as conn:
        conn.execute("UPDATE accounts SET balance = balance - 99900 WHERE id = 'ACC-PERS-01'")

    p = initiate_payment("ACC-BIZ-01", -to_paise(300), "Interrupted Payment")
    # Also create a stale pending payment from 2 hours ago
    p_pend = initiate_payment("ACC-BIZ-01", -to_paise(400), "Stale Pending Payment")
    transition_payment(p_pend["id"], "pending")
    old_ts = (datetime.now() - timedelta(hours=2)).strftime("%Y-%m-%d %H:%M:%S")
    with transaction() as conn:
        conn.execute("UPDATE payments SET created_at = ? WHERE id = ?", (old_ts, p_pend["id"]))
        conn.execute("UPDATE transactions SET date = ? WHERE id = ?", (old_ts, p_pend["tx_id"]))

    stuck_report = reconcile(pending_threshold_minutes=30)
    assert stuck_report["stuck_pending_count"] >= 1

    # Startup recovery resolves incomplete initiated and stale pending payments safely
    rec = recover_incomplete_operations(stale_minutes=30)
    assert p["id"] in rec["recovered_initiated"]
    assert p_pend["id"] in rec["recovered_pending"]
    assert execute_query("SELECT status FROM payments WHERE id = ?", (p["id"],))[0]["status"] == "failed"
    assert execute_query("SELECT status FROM payments WHERE id = ?", (p_pend["id"],))[0]["status"] == "failed"
    assert rec["reconciliation"]["healthy"] is True
