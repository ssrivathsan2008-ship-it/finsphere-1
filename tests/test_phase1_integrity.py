"""
Phase 1 Data Integrity Acceptance Tests:
- Seed ledger consistency and integer paise storage
- Double approval rejection and ID-based transaction linking
- Overdraft protection (InsufficientFunds) across every debit path
- Idempotency key replay protection across write operations
- Atomic rollback on mid-operation exceptions
- Append-only audit log and reversal ledger rows
"""

from datetime import date, datetime
from decimal import Decimal
import pytest

from finsphere.database import db
from finsphere.database.db import execute_query
from finsphere.exceptions import DatabaseConnectionError, InsufficientFunds, InvalidApprovalState
from finsphere.modules.business import (
    create_invoice,
    mark_invoice_paid,
    record_inventory_expense,
    record_sale,
)
from finsphere.modules.family import (
    disburse_allowance,
    request_teen_transaction,
    review_approval,
)
from finsphere.modules.personal import (
    add_savings_goal,
    add_transaction,
    contribute_to_goal,
    reverse_transaction,
)
from finsphere.money import to_paise


def assert_all_accounts_balanced():
    accounts = execute_query("SELECT id, balance FROM accounts")
    assert len(accounts) >= 4
    for acc in accounts:
        assert isinstance(acc["balance"], int)
        ledger = execute_query(
            "SELECT COALESCE(SUM(amount), 0) AS total FROM transactions WHERE account_id = ? AND status = 'completed'",
            (acc["id"],),
        )
        assert acc["balance"] == ledger[0]["total"], (
            f"{acc['id']} balance {acc['balance']} != completed ledger sum {ledger[0]['total']}"
        )


def test_seed_data_paise_and_ledger_sum():
    assert_all_accounts_balanced()
    txs = execute_query("SELECT amount FROM transactions")
    assert all(isinstance(t["amount"], int) for t in txs)


def test_double_approval_rejected_and_charged_once():
    before = execute_query("SELECT balance FROM accounts WHERE id = 'ACC-TEEN-01'")[0]["balance"]
    ok, _, apr_id = request_teen_transaction(
        "ACC-TEEN-01",
        "ACC-PARENT-01",
        to_paise(2000),
        "Shared Description Item",
        category="Electronics",
    )
    assert ok is False

    # Create a second approval with identical description to ensure linking is by ID, not description
    ok2, _, apr_id_2 = request_teen_transaction(
        "ACC-TEEN-01",
        "ACC-PARENT-01",
        to_paise(1800),
        "Shared Description Item",
        category="Electronics",
    )
    assert ok2 is False
    assert apr_id != apr_id_2

    assert review_approval(apr_id, "approved", "First approval") is True
    after_first = execute_query("SELECT balance FROM accounts WHERE id = 'ACC-TEEN-01'")[0]["balance"]
    assert after_first == before - to_paise(2000)

    # Second approval of the same request must be rejected and not charge teen again
    with pytest.raises(InvalidApprovalState):
        review_approval(apr_id, "approved", "Double approval")
    with pytest.raises(InvalidApprovalState):
        review_approval(apr_id, "rejected", "Reject after approve")

    after_second = execute_query("SELECT balance FROM accounts WHERE id = 'ACC-TEEN-01'")[0]["balance"]
    assert after_second == after_first

    # Second distinct approval with same description must still be pending
    apr2_row = execute_query("SELECT * FROM family_approvals WHERE id = ?", (apr_id_2,))[0]
    assert apr2_row["status"] == "pending"
    linked_tx2 = execute_query("SELECT * FROM transactions WHERE id = ?", (apr2_row["linked_tx_id"],))[0]
    assert linked_tx2["status"] == "pending_approval"

    assert_all_accounts_balanced()


def test_overdraft_rejected_on_every_debit_path():
    # 1. Personal expense
    pers_bal = execute_query("SELECT balance FROM accounts WHERE id = 'ACC-PERS-01'")[0]["balance"]
    with pytest.raises(InsufficientFunds):
        add_transaction("ACC-PERS-01", "Overdraft Expense", pers_bal + 100, "expense")

    # 2. Savings goal contribution
    goal_id = add_savings_goal("ACC-PERS-01", "Test Goal", to_paise(100000), "2027-12-31")
    with pytest.raises(InsufficientFunds):
        contribute_to_goal(goal_id, pers_bal + 100, "ACC-PERS-01")

    # 3. Payable invoice payment
    biz_bal = execute_query("SELECT balance FROM accounts WHERE id = 'ACC-BIZ-01'")[0]["balance"]
    payable_id = create_invoice(
        "ACC-BIZ-01",
        "BILL-OVR-01",
        "Big Vendor",
        biz_bal + 500,
        "2027-01-01",
        inv_type="payable",
    )
    with pytest.raises(InsufficientFunds):
        mark_invoice_paid(payable_id)

    # 4. Business inventory expense
    with pytest.raises(InsufficientFunds):
        record_inventory_expense("ACC-BIZ-01", "Server Rack", "Hardware", 1, biz_bal + 500, "Supplier")

    # 5. Allowance disbursal
    parent_bal = execute_query("SELECT balance FROM accounts WHERE id = 'ACC-PARENT-01'")[0]["balance"]
    with pytest.raises(InsufficientFunds):
        disburse_allowance("ACC-PARENT-01", "ACC-TEEN-01", parent_bal + 500)

    # 6. Teen spend (both under-limit & over-limit)
    teen_bal = execute_query("SELECT balance FROM accounts WHERE id = 'ACC-TEEN-01'")[0]["balance"]
    with pytest.raises(InsufficientFunds):
        request_teen_transaction("ACC-TEEN-01", "ACC-PARENT-01", teen_bal + 500, "Too Expensive")

    # 7. Approval-time balance re-check:
    # Request within current balance (above spending limit), then drain teen balance before parent approves
    ok, _, apr_id = request_teen_transaction("ACC-TEEN-01", "ACC-PARENT-01", to_paise(2500), "Expensive Headphones")
    assert ok is False
    # Drain teen balance via an under-limit spend so balance < 2500 INR
    request_teen_transaction("ACC-TEEN-01", "ACC-PARENT-01", to_paise(1200), "Snacks")
    with pytest.raises(InsufficientFunds):
        review_approval(apr_id, "approved", "Should fail balance re-check")

    # Approval must still be pending and unchanged
    apr_row = execute_query("SELECT status FROM family_approvals WHERE id = ?", (apr_id,))[0]
    assert apr_row["status"] == "pending"

    assert_all_accounts_balanced()


def test_idempotency_key_creates_single_ledger_row():
    before_bal = execute_query("SELECT balance FROM accounts WHERE id = 'ACC-PERS-01'")[0]["balance"]
    key = "idem-pers-tx-001"

    r1 = add_transaction(
        "ACC-PERS-01",
        "Coffee Shop",
        to_paise(250),
        "expense",
        category="Dining & Takeout",
        idempotency_key=key,
    )
    r2 = add_transaction(
        "ACC-PERS-01",
        "Coffee Shop",
        to_paise(250),
        "expense",
        category="Dining & Takeout",
        idempotency_key=key,
    )
    assert r1 == r2

    rows = execute_query("SELECT * FROM transactions WHERE idempotency_key = ?", (key,))
    assert len(rows) == 1
    after_bal = execute_query("SELECT balance FROM accounts WHERE id = 'ACC-PERS-01'")[0]["balance"]
    assert after_bal == before_bal - to_paise(250)

    # Also check business sale & allowance idempotency
    sale1 = record_sale("ACC-BIZ-01", "Acme", to_paise(10000), "Consulting", idempotency_key="idem-sale-1")
    sale2 = record_sale("ACC-BIZ-01", "Acme", to_paise(10000), "Consulting", idempotency_key="idem-sale-1")
    assert sale1 == sale2
    assert len(execute_query("SELECT * FROM transactions WHERE idempotency_key = 'idem-sale-1'")) == 1

    disb1 = disburse_allowance("ACC-PARENT-01", "ACC-TEEN-01", to_paise(1000), idempotency_key="idem-allow-1")
    disb2 = disburse_allowance("ACC-PARENT-01", "ACC-TEEN-01", to_paise(1000), idempotency_key="idem-allow-1")
    assert disb1 == disb2
    assert len(execute_query("SELECT * FROM transactions WHERE id = ?", (disb1["parent_tx_id"],))) == 1
    assert len(execute_query("SELECT * FROM transactions WHERE id = ?", (disb1["teen_tx_id"],))) == 1

    assert_all_accounts_balanced()


def test_mid_operation_exception_rolls_back_atomically(monkeypatch):
    before_pers = execute_query("SELECT balance FROM accounts WHERE id = 'ACC-PERS-01'")[0]["balance"]
    before_tx_count = execute_query("SELECT COUNT(*) AS c FROM transactions")[0]["c"]
    before_audit_count = execute_query("SELECT COUNT(*) AS c FROM audit_log")[0]["c"]

    from finsphere.modules import personal as personal_mod

    def boom(*args, **kwargs):
        raise RuntimeError("Simulated mid-transaction crash")

    monkeypatch.setattr(personal_mod, "log_audit", boom)

    with pytest.raises(RuntimeError, match="Simulated mid-transaction crash"):
        add_transaction("ACC-PERS-01", "Crash Test", to_paise(500), "expense", category="Shopping")

    after_pers = execute_query("SELECT balance FROM accounts WHERE id = 'ACC-PERS-01'")[0]["balance"]
    after_tx_count = execute_query("SELECT COUNT(*) AS c FROM transactions")[0]["c"]
    after_audit_count = execute_query("SELECT COUNT(*) AS c FROM audit_log")[0]["c"]

    assert after_pers == before_pers
    assert after_tx_count == before_tx_count
    assert after_audit_count == before_audit_count
    assert_all_accounts_balanced()


def test_audit_log_append_only_and_reversal_rows():
    res = add_transaction("ACC-PERS-01", "Wrong Charge", to_paise(500), "expense", category="Shopping")
    bal_after_charge = execute_query("SELECT balance FROM accounts WHERE id = 'ACC-PERS-01'")[0]["balance"]

    rev = reverse_transaction(res["id"], reason="Customer refund")
    bal_after_rev = execute_query("SELECT balance FROM accounts WHERE id = 'ACC-PERS-01'")[0]["balance"]
    assert bal_after_rev == bal_after_charge + to_paise(500)

    # Original row must remain untouched
    orig_row = execute_query("SELECT * FROM transactions WHERE id = ?", (res["id"],))[0]
    assert orig_row["amount"] == -to_paise(500)
    assert orig_row["status"] == "completed"

    rev_row = execute_query("SELECT * FROM transactions WHERE id = ?", (rev["id"],))[0]
    assert rev_row["reversal_of"] == res["id"]
    assert rev_row["amount"] == to_paise(500)

    # Verify audit_log captured both events and is append-only
    audits = execute_query("SELECT * FROM audit_log WHERE entity_id IN (?, ?)", (res["id"], rev["id"]))
    assert len(audits) == 2

    with pytest.raises(db.DatabaseError, match="append-only"):
        with db.transaction() as conn:
            conn.execute("DELETE FROM audit_log WHERE id = ?", (audits[0]["id"],))

    with pytest.raises(db.DatabaseError, match="append-only"):
        with db.transaction() as conn:
            conn.execute("UPDATE audit_log SET action = 'tampered' WHERE id = ?", (audits[0]["id"],))

    # Verify transactions ledger immutability triggers (no delete, no amount/account change)
    with pytest.raises(db.DatabaseError, match="append-only|immutable"):
        with db.transaction() as conn:
            conn.execute("UPDATE transactions SET amount = ? WHERE id = ?", (999999, res["id"]))

    with pytest.raises(db.DatabaseError, match="append-only|immutable"):
        with db.transaction() as conn:
            conn.execute("UPDATE transactions SET account_id = 'ACC-BIZ-01' WHERE id = ?", (res["id"],))

    with pytest.raises(db.DatabaseError, match="append-only|immutable"):
        with db.transaction() as conn:
            conn.execute("DELETE FROM transactions WHERE id = ?", (res["id"],))

    # Verify ledger_check view shows 0 drift across all accounts after seed + transactions + reversals
    drift_rows = execute_query("SELECT * FROM ledger_check WHERE drift <> 0")
    assert drift_rows == []
    check_rows = execute_query("SELECT * FROM ledger_check")
    assert len(check_rows) >= 4
    assert all(r["balance"] == r["ledger_sum"] and r["drift"] == 0 for r in check_rows)

    assert_all_accounts_balanced()


def test_central_value_normalization_and_friendly_db_errors(monkeypatch):
    normalized = db._normalize_row({
        "dt": datetime(2026, 12, 5, 6, 30, 0),
        "d": date(2026, 12, 5),
        "sum_int": Decimal("42000"),
        "avg_float": Decimal("125.75"),
    })
    assert normalized == {
        "dt": "2026-12-05T06:30:00",
        "d": "2026-12-05",
        "sum_int": 42000,
        "avg_float": 125.75,
    }
    assert isinstance(normalized["sum_int"], int)

    monkeypatch.setattr(db, "_OVERRIDE_DB_PATH", None)
    monkeypatch.delenv("FINSPHERE_DB_PATH", raising=False)
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.setattr(db, "_read_secrets_database_url", lambda: None)
    with pytest.raises(DatabaseConnectionError, match="Postgres URI missing"):
        db.verify_database_connection()
