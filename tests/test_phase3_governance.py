"""
Phase 3 Family Governance Acceptance Tests:
- Per-transaction, daily, monthly, and per-category limit enforcement
- Approval 48h expiry and expire_stale_approvals() job
- Scheduled monthly allowance last_disbursed_month double-pay guard & parent balance check
- Teen real merchant field + duplicate & anomaly checks
- Salted PIN verification and service-layer Parent vs Teen role enforcement
"""

from datetime import datetime, timedelta
import pytest

from finsphere.database.db import execute_query
from finsphere.exceptions import InsufficientFunds, InvalidApprovalState
from finsphere.modules.auth import (
    DEFAULT_PARENT_PIN,
    DEFAULT_TEEN_PIN,
    authenticate_profile,
    set_active_auth,
    switch_profile_locked,
    verify_pin,
)
from finsphere.modules.family import (
    disburse_allowance,
    disburse_monthly_allowance,
    expire_stale_approvals,
    get_pending_approvals,
    get_teen_limit_usage,
    request_teen_transaction,
    review_approval,
    set_category_limit,
    update_daily_limit,
    update_monthly_allowance,
    update_monthly_limit,
    update_spending_limit,
)
from finsphere.money import to_paise
from tests.test_phase1_integrity import assert_all_accounts_balanced


def test_four_tier_limit_enforcement():
    # Give teen sufficient balance for multi-step spend tests
    disburse_allowance("ACC-PARENT-01", "ACC-TEEN-01", to_paise(15000))

    # Set clear limits: per-tx 1000, daily 1500, monthly 2200, Education cap 1200
    update_spending_limit("ACC-TEEN-01", to_paise(1000))
    update_daily_limit("ACC-TEEN-01", to_paise(1500))
    update_monthly_limit("ACC-TEEN-01", to_paise(2200))
    set_category_limit("ACC-TEEN-01", "Education", to_paise(1200))

    # 1. Per-transaction limit exceeded (1100 > 1000)
    ok1, msg1, apr1 = request_teen_transaction(
        "ACC-TEEN-01", "ACC-PARENT-01", to_paise(1100), "Textbook Set", category="Education", merchant="Crossword"
    )
    assert ok1 is False
    assert "Per-transaction" in msg1
    apr1_row = execute_query("SELECT * FROM family_approvals WHERE id = ?", (apr1,))[0]
    assert apr1_row["merchant"] == "Crossword"
    assert "Per-transaction" in apr1_row["limit_reason"]

    # 2. Daily limit exceeded: spend 900 (auto-ok), then 700 (total 1600 > 1500 daily)
    ok2, _, _ = request_teen_transaction(
        "ACC-TEEN-01", "ACC-PARENT-01", to_paise(900), "Lab Notebook", category="Education", merchant="BookMart"
    )
    assert ok2 is True
    ok3, msg3, apr3 = request_teen_transaction(
        "ACC-TEEN-01", "ACC-PARENT-01", to_paise(700), "Bus Pass", category="Transportation", merchant="Metro Rail"
    )
    assert ok3 is False
    assert "Daily limit" in msg3
    apr3_row = execute_query("SELECT * FROM family_approvals WHERE id = ?", (apr3,))[0]
    assert "Daily limit" in apr3_row["limit_reason"]

    # 3. Category limit exceeded: Education already 900, now request 400 in Education (1300 > 1200)
    # Raise daily limit first so only Category limit triggers
    update_daily_limit("ACC-TEEN-01", to_paise(5000))
    ok4, msg4, apr4 = request_teen_transaction(
        "ACC-TEEN-01", "ACC-PARENT-01", to_paise(400), "Python Course", category="Education", merchant="Udemy"
    )
    assert ok4 is False
    assert "Category limit" in msg4
    apr4_row = execute_query("SELECT * FROM family_approvals WHERE id = ?", (apr4,))[0]
    assert "Category limit" in apr4_row["limit_reason"]

    # 4. Monthly limit exceeded: spent 900 so far; spend 900 (1800) ok, then 500 (2300 > 2200 monthly)
    ok5, _, _ = request_teen_transaction(
        "ACC-TEEN-01", "ACC-PARENT-01", to_paise(900), "Lunch Box", category="Dining & Takeout", merchant="Subway"
    )
    assert ok5 is True
    ok6, msg6, apr6 = request_teen_transaction(
        "ACC-TEEN-01", "ACC-PARENT-01", to_paise(500), "Fruit Bowl", category="Groceries", merchant="Blinkit"
    )
    assert ok6 is False
    assert "Monthly limit" in msg6
    apr6_row = execute_query("SELECT * FROM family_approvals WHERE id = ?", (apr6,))[0]
    assert "Monthly limit" in apr6_row["limit_reason"]

    usage = get_teen_limit_usage("ACC-TEEN-01")
    assert usage["daily_spent"] >= to_paise(1800)
    assert usage["monthly_spent"] >= to_paise(1800)
    assert_all_accounts_balanced()


def test_approval_expiry_and_stale_job():
    ok, _, apr_id = request_teen_transaction(
        "ACC-TEEN-01",
        "ACC-PARENT-01",
        to_paise(2500),
        "Tablet Stylus",
        category="Electronics",
        merchant="Apple Store",
    )
    assert ok is False

    apr_row = execute_query("SELECT * FROM family_approvals WHERE id = ?", (apr_id,))[0]
    assert apr_row["expires_at"] is not None

    # Before expiry: nothing expired
    assert apr_id not in expire_stale_approvals(now_dt=datetime.now())

    # Simulate 49 hours later: expire_stale_approvals marks it expired and linked tx rejected
    future = datetime.now() + timedelta(hours=49)
    expired = expire_stale_approvals(now_dt=future)
    assert apr_id in expired

    updated = execute_query("SELECT * FROM family_approvals WHERE id = ?", (apr_id,))[0]
    assert updated["status"] == "expired"
    linked_tx = execute_query("SELECT * FROM transactions WHERE id = ?", (updated["linked_tx_id"],))[0]
    assert linked_tx["status"] == "rejected"

    with pytest.raises(InvalidApprovalState):
        review_approval(apr_id, "approved", "Too late")

    assert_all_accounts_balanced()


def test_monthly_allowance_double_pay_guard_and_parent_balance():
    month = datetime.now().strftime("%Y-%m")
    res = disburse_monthly_allowance("ACC-PARENT-01", "ACC-TEEN-01", month_year=month)
    assert res["amount"] == to_paise(5000)

    # Second scheduled disbursal in the same month must fail
    with pytest.raises(ValueError, match="already been disbursed"):
        disburse_monthly_allowance("ACC-PARENT-01", "ACC-TEEN-01", month_year=month)

    # Next month allowed if parent has funds; blocked by InsufficientFunds if too high
    next_month = (datetime.now() + timedelta(days=32)).strftime("%Y-%m")
    parent_bal = execute_query("SELECT balance FROM accounts WHERE id = 'ACC-PARENT-01'")[0]["balance"]
    update_monthly_allowance("ACC-TEEN-01", parent_bal + to_paise(100))
    with pytest.raises(InsufficientFunds):
        disburse_monthly_allowance("ACC-PARENT-01", "ACC-TEEN-01", month_year=next_month)

    assert_all_accounts_balanced()


def test_teen_merchant_and_duplicate_anomaly_checks():
    now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    ok1, _, tx1_id = request_teen_transaction(
        "ACC-TEEN-01",
        "ACC-PARENT-01",
        to_paise(400),
        "Game Pass Topup",
        category="Entertainment",
        merchant="Xbox Store",
    )
    assert ok1 is True
    tx1 = execute_query("SELECT * FROM transactions WHERE id = ?", (tx1_id,))[0]
    assert tx1["merchant"] == "Xbox Store"

    # Duplicate teen purchase within 48h must be flagged
    ok2, msg2, tx2_id = request_teen_transaction(
        "ACC-TEEN-01",
        "ACC-PARENT-01",
        to_paise(400),
        "Game Pass Topup",
        category="Entertainment",
        merchant="Xbox Store",
    )
    assert ok2 is False
    assert "duplicate" in msg2.lower()
    tx2 = execute_query("SELECT * FROM transactions WHERE id = ?", (tx2_id,))[0]
    assert tx2["status"] == "flagged"
    assert tx2["is_duplicate"] == 1
    assert tx2["merchant"] == "Xbox Store"

    # High-risk keyword triggers anomaly on teen transaction
    ok3, _, tx3_id = request_teen_transaction(
        "ACC-TEEN-01",
        "ACC-PARENT-01",
        to_paise(250),
        "Crypto Token Gift",
        category="Shopping",
        merchant="Unknown P2P Desk",
    )
    assert ok3 is True
    tx3 = execute_query("SELECT * FROM transactions WHERE id = ?", (tx3_id,))[0]
    assert tx3["is_suspicious"] == 1
    assert tx3["merchant"] == "Unknown P2P Desk"
    assert_all_accounts_balanced()


def test_pin_auth_and_service_layer_role_enforcement():
    assert verify_pin("parent", DEFAULT_PARENT_PIN) is True
    assert verify_pin("parent", "9999") is False
    assert verify_pin("teen", DEFAULT_TEEN_PIN) is True
    assert verify_pin("teen", "1111") is False

    # Create a pending approval while Parent is unlocked
    ok, _, apr_id = request_teen_transaction(
        "ACC-TEEN-01", "ACC-PARENT-01", to_paise(2200), "Roller Skates", category="Shopping", merchant="Decathlon"
    )
    assert ok is False

    # Wrong PIN fails
    with pytest.raises(PermissionError):
        authenticate_profile("parent", "9999")

    # Locked Parent cannot view queue, approve, disburse, or change limits
    switch_profile_locked("parent")
    for fn in (
        lambda: get_pending_approvals("ACC-PARENT-01"),
        lambda: review_approval(apr_id, "approved"),
        lambda: update_spending_limit("ACC-TEEN-01", to_paise(2000)),
        lambda: update_daily_limit("ACC-TEEN-01", to_paise(4000)),
        lambda: update_monthly_limit("ACC-TEEN-01", to_paise(12000)),
        lambda: set_category_limit("ACC-TEEN-01", "Shopping", to_paise(4000)),
        lambda: update_monthly_allowance("ACC-TEEN-01", to_paise(6000)),
        lambda: disburse_allowance("ACC-PARENT-01", "ACC-TEEN-01", to_paise(500)),
        lambda: disburse_monthly_allowance("ACC-PARENT-01", "ACC-TEEN-01"),
    ):
        with pytest.raises(PermissionError):
            fn()

    # Unlocked Teen also cannot view queue, approve, disburse, or change limits
    authenticate_profile("teen", DEFAULT_TEEN_PIN)
    for fn in (
        lambda: get_pending_approvals("ACC-PARENT-01"),
        lambda: review_approval(apr_id, "approved"),
        lambda: update_spending_limit("ACC-TEEN-01", to_paise(2000)),
        lambda: update_daily_limit("ACC-TEEN-01", to_paise(4000)),
        lambda: update_monthly_limit("ACC-TEEN-01", to_paise(12000)),
        lambda: set_category_limit("ACC-TEEN-01", "Shopping", to_paise(4000)),
        lambda: update_monthly_allowance("ACC-TEEN-01", to_paise(6000)),
        lambda: disburse_allowance("ACC-PARENT-01", "ACC-TEEN-01", to_paise(500)),
        lambda: disburse_monthly_allowance("ACC-PARENT-01", "ACC-TEEN-01"),
    ):
        with pytest.raises(PermissionError):
            fn()

    # Unlocked Parent succeeds
    authenticate_profile("parent", DEFAULT_PARENT_PIN)
    assert any(a["id"] == apr_id for a in get_pending_approvals("ACC-PARENT-01"))
    assert review_approval(apr_id, "approved", "Unlocked parent approved") is True

    # Even with None auth, require_parent rejects
    set_active_auth(None)
    with pytest.raises(PermissionError):
        get_pending_approvals("ACC-PARENT-01")

    authenticate_profile("parent", DEFAULT_PARENT_PIN)
    assert_all_accounts_balanced()
