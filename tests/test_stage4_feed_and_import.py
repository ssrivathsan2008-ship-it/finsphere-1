"""
Stage 4 Acceptance Tests: CSV Import Deduplication & Simulated HMAC UPI Feed Ingestion.
Tests:
- Duplicate webhook event processed exactly once
- Bad HMAC signature rejected and audited without ledger mutation
- Re-uploaded CSV file rejected and overlapping statements not double-counted
- Out-of-order delivery (succeeded before pending) creates 1 transaction without regressing state
- Failure event enters retry flow and recovers via retry_failed()
- ledger_check drift == 0 after every scenario
"""

import pytest

from finsphere.database.db import execute_query
from finsphere.modules.auth import login_user, set_active_auth
from finsphere.modules.feed_ingestion import (
    InvalidFeedSignature,
    SimulatedUPIProvider,
    get_feed_events,
    ingest_feed_event,
    simulate_and_ingest_upi_scenario,
)
from finsphere.modules.reliability import get_payments, retry_failed
from finsphere.modules.transaction_tracker import DuplicateCSVImportError, import_csv_transactions
from finsphere.money import to_paise


def _assert_zero_ledger_drift():
    drift_rows = execute_query("SELECT * FROM ledger_check WHERE drift <> 0")
    assert drift_rows == []


def test_duplicate_event_processed_once_and_zero_drift():
    set_active_auth(None)
    biz = login_user("nexar", "DemoBiz!2026")
    bal_before = execute_query("SELECT balance FROM accounts WHERE id = 'ACC-BIZ-01'")[0]["balance"]

    provider = SimulatedUPIProvider()
    events = provider.emit_events("duplicate_delivery", "ACC-BIZ-01", to_paise(1250), merchant="Acme UPI")
    assert len(events) == 2
    raw1, sig1 = events[0]
    raw2, sig2 = events[1]

    res1 = ingest_feed_event(raw1, sig1, adapter=provider, actor=biz)
    res2 = ingest_feed_event(raw2, sig2, adapter=provider, actor=biz)

    assert res1["status"] == "processed"
    assert res1["duplicate"] is False
    assert res2["status"] == "ignored_duplicate"
    assert res2["duplicate"] is True
    assert res1["linked_payment_id"] == res2["linked_payment_id"]

    # Balance changed ONCE and only ONE transaction exists
    bal_after = execute_query("SELECT balance FROM accounts WHERE id = 'ACC-BIZ-01'")[0]["balance"]
    assert bal_after == bal_before + to_paise(1250)

    pay = get_payments("ACC-BIZ-01", actor=biz)
    matched = [p for p in pay if p["id"] == res1["linked_payment_id"]]
    assert len(matched) == 1
    assert matched[0]["status"] == "completed"

    tx_rows = execute_query("SELECT * FROM transactions WHERE payment_id = ?", (res1["linked_payment_id"],))
    assert len(tx_rows) == 1
    assert len(get_feed_events("ACC-BIZ-01", actor=biz)) == 1
    _assert_zero_ledger_drift()


def test_bad_signature_rejected_and_audited():
    set_active_auth(None)
    biz = login_user("nexar", "DemoBiz!2026")
    bal_before = execute_query("SELECT balance FROM accounts WHERE id = 'ACC-BIZ-01'")[0]["balance"]

    provider = SimulatedUPIProvider()
    raw, _good_sig = provider.emit_events("success", "ACC-BIZ-01", to_paise(500))[1]

    with pytest.raises(InvalidFeedSignature):
        ingest_feed_event(raw, "0" * 64, adapter=provider, actor=biz)

    bal_after = execute_query("SELECT balance FROM accounts WHERE id = 'ACC-BIZ-01'")[0]["balance"]
    assert bal_after == bal_before

    fevs = execute_query("SELECT * FROM feed_events WHERE account_id = 'ACC-BIZ-01' AND status = 'rejected'")
    assert len(fevs) == 1
    audits = execute_query("SELECT * FROM audit_log WHERE action = 'feed_signature_rejected'")
    assert len(audits) == 1
    _assert_zero_ledger_drift()


def test_out_of_order_delivery_and_failure_retry_flow():
    set_active_auth(None)
    biz = login_user("nexar", "DemoBiz!2026")
    bal_before = execute_query("SELECT balance FROM accounts WHERE id = 'ACC-BIZ-01'")[0]["balance"]

    # 1. Out-of-order: payment.succeeded arrives BEFORE payment.pending
    ooo_results = simulate_and_ingest_upi_scenario("out_of_order", "ACC-BIZ-01", to_paise(2000), actor=biz)
    assert ooo_results[0]["event_type"] == "payment.succeeded"
    assert ooo_results[0]["status"] == "processed"
    assert ooo_results[1]["event_type"] == "payment.pending"
    assert ooo_results[1]["status"] == "ignored_out_of_order"

    bal_mid = execute_query("SELECT balance FROM accounts WHERE id = 'ACC-BIZ-01'")[0]["balance"]
    assert bal_mid == bal_before + to_paise(2000)

    pay_row = execute_query("SELECT * FROM payments WHERE id = ?", (ooo_results[0]["linked_payment_id"],))[0]
    assert pay_row["status"] == "completed"

    # 2. Failure event routes into failed state + payment_attempts, then retry_failed() recovers
    fail_results = simulate_and_ingest_upi_scenario("failure", "ACC-BIZ-01", -to_paise(750), actor=biz)
    fail_pay_id = fail_results[1]["linked_payment_id"]
    assert execute_query("SELECT status FROM payments WHERE id = ?", (fail_pay_id,))[0]["status"] == "failed"
    attempts_before = execute_query("SELECT * FROM payment_attempts WHERE payment_id = ?", (fail_pay_id,))
    assert len(attempts_before) == 1
    assert attempts_before[0]["status"] == "failed"

    retry_res = retry_failed(payment_id=fail_pay_id, force_ready=True, actor=biz)
    assert fail_pay_id in retry_res["succeeded"]
    assert execute_query("SELECT status FROM payments WHERE id = ?", (fail_pay_id,))[0]["status"] == "completed"

    attempts_after = execute_query("SELECT * FROM payment_attempts WHERE payment_id = ?", (fail_pay_id,))
    assert len(attempts_after) == 2
    assert attempts_after[-1]["status"] == "completed"

    bal_end = execute_query("SELECT balance FROM accounts WHERE id = 'ACC-BIZ-01'")[0]["balance"]
    assert bal_end == bal_mid - to_paise(750)
    _assert_zero_ledger_drift()


def test_csv_reuploaded_file_rejected_and_overlapping_not_double_counted():
    set_active_auth(None)
    ind = login_user("alex", "DemoInd!2026")
    bal_start = execute_query("SELECT balance FROM accounts WHERE id = 'ACC-PERS-01'")[0]["balance"]

    stmt_a = (
        "date,description,amount\n"
        "2026-12-01,Consulting Payment,10000.00\n"
        "2026-12-02,BigBasket Fresh Order,-1200.00\n"
    ).encode("utf-8")
    r_a = import_csv_transactions("ACC-PERS-01", stmt_a, filename="bank_dec_a.csv", actor=ind)
    assert r_a["rows_imported"] == 2

    # Identical re-upload rejected
    with pytest.raises(DuplicateCSVImportError):
        import_csv_transactions("ACC-PERS-01", stmt_a, filename="bank_dec_a_copy.csv", actor=ind)

    # Overlapping export containing exact BigBasket row again + 1 new Metro expense
    stmt_b = (
        "date,description,amount\n"
        "2026-12-02,BigBasket Fresh Order,-1200.00\n"
        "2026-12-03,Metro Card Recharge,-500.00\n"
    ).encode("utf-8")
    r_b = import_csv_transactions("ACC-PERS-01", stmt_b, filename="bank_dec_b.csv", actor=ind)
    assert r_b["rows_skipped_duplicate"] == 1
    assert r_b["rows_imported"] == 1

    bal_end = execute_query("SELECT balance FROM accounts WHERE id = 'ACC-PERS-01'")[0]["balance"]
    assert bal_end == bal_start + to_paise(10000 - 1200 - 500)
    _assert_zero_ledger_drift()
