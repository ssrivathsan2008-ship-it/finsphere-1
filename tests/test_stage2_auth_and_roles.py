"""
Stage 2 Acceptance Tests: Real Logins, Roles, Lockout, Family Links, and Parent PIN.
Tests:
- bcrypt password hashing, login/logout session Actor, and 10-minute lockout after 5 failures
- Wrong-role and cross-account PermissionDenied at the service layer
- Teen cannot view approval queue, approve/reject, disburse, or modify limits
- Parent cannot reach an unlinked teen account
- Parent approval requires valid 4-digit PIN and audits failed PIN attempts
"""

from datetime import datetime, timedelta
import pytest

from finsphere.database.db import execute_query, transaction
from finsphere.exceptions import PermissionDenied
from finsphere.modules.auth import (
    DEFAULT_PARENT_PIN,
    Actor,
    create_user,
    get_active_actor,
    login_user,
    logout_user,
    set_active_actor,
    set_active_auth,
    verify_password,
)
from finsphere.modules.business import get_cash_flow_metrics, record_sale
from finsphere.modules.family import (
    disburse_allowance,
    disburse_monthly_allowance,
    get_family_accounts,
    get_linked_teens,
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
from finsphere.modules.personal import add_transaction, get_transactions
from finsphere.modules.upi import initiate_upi_payment
from finsphere.money import to_paise


def _clear_legacy_auth():
    set_active_auth(None)
    set_active_actor(None)


def test_bcrypt_seeded_users_login_logout_and_audit():
    _clear_legacy_auth()

    ind_row = execute_query("SELECT * FROM app_users WHERE username = 'alex'")[0]
    assert ind_row["password_hash"].startswith("$2")
    assert verify_password("DemoInd!2026", ind_row["password_hash"]) is True
    assert verify_password("wrongpass", ind_row["password_hash"]) is False

    # Unauthenticated call without Actor or Auth must be rejected
    with pytest.raises(PermissionDenied):
        add_transaction("ACC-PERS-01", "Unauth Spend", to_paise(100), "expense")

    ind_actor = login_user("alex", "DemoInd!2026")
    assert isinstance(ind_actor, Actor)
    assert ind_actor.role == "individual"
    assert ind_actor.allowed_account_ids == ("ACC-PERS-01",)
    assert get_active_actor() == ind_actor

    tx = add_transaction("ACC-PERS-01", "Book Purchase", to_paise(350), "expense", actor=ind_actor)
    audits = execute_query("SELECT actor FROM audit_log WHERE entity_id = ?", (tx["id"],))
    assert audits[0]["actor"] == "individual:alex"

    logout_user(ind_actor)
    assert get_active_actor() is None


def test_lockout_for_10_minutes_after_5_failed_logins():
    _clear_legacy_auth()
    t0 = datetime(2026, 12, 5, 10, 0, 0)

    # 4 failed attempts keep account unlocked
    for i in range(4):
        with pytest.raises(PermissionDenied, match="Invalid username or password"):
            login_user("alex@finsphere.demo", "BadPassword!", now_dt=t0 + timedelta(seconds=i))

    # 5th failed attempt triggers 10-minute lockout
    with pytest.raises(PermissionDenied, match="locked for 10 minutes"):
        login_user("alex", "BadPassword!", now_dt=t0 + timedelta(seconds=10))

    # Even the RIGHT password must fail during the 10-minute lockout window
    with pytest.raises(PermissionDenied, match="Account locked"):
        login_user("alex", "DemoInd!2026", now_dt=t0 + timedelta(minutes=5))

    # After 10 minutes have elapsed from the 5th failure (10:00:10 -> 10:10:15), valid login succeeds
    actor = login_user("alex", "DemoInd!2026", now_dt=t0 + timedelta(minutes=10, seconds=15))
    assert actor.role == "individual"
    row = execute_query("SELECT failed_login_attempts, locked_until FROM app_users WHERE id = ?", (actor.user_id,))[0]
    assert row["failed_login_attempts"] == 0
    assert row["locked_until"] is None


def test_wrong_role_and_cross_account_denial_at_service_level():
    _clear_legacy_auth()

    ind = login_user("alex", "DemoInd!2026")
    biz = login_user("nexar", "DemoBiz!2026")
    teen = login_user("aarav", "DemoTeen!2026")
    parent = login_user("rajesh", "DemoParent!2026")

    # Individual cannot touch Business, Parent, or Teen accounts
    with pytest.raises(PermissionDenied):
        record_sale("ACC-BIZ-01", "Client", to_paise(1000), "Unauthorized sale", actor=ind)
    with pytest.raises(PermissionDenied):
        get_cash_flow_metrics("ACC-BIZ-01", actor=ind)
    with pytest.raises(PermissionDenied):
        get_family_accounts(actor=ind)
    with pytest.raises(PermissionDenied):
        initiate_upi_payment("ACC-BIZ-01", "vpa@upi", "Vendor", to_paise(100), actor=ind)

    # Business owner cannot touch Personal or Family accounts
    with pytest.raises(PermissionDenied):
        add_transaction("ACC-PERS-01", "Wrong owner", to_paise(100), "expense", actor=biz)
    with pytest.raises(PermissionDenied):
        get_transactions("ACC-PERS-01", actor=biz)
    with pytest.raises(PermissionDenied):
        get_teen_limit_usage("ACC-TEEN-01", actor=biz)

    # Parent cannot touch Individual or Business accounts directly
    with pytest.raises(PermissionDenied):
        add_transaction("ACC-PERS-01", "Wrong role personal", to_paise(100), "expense", actor=parent)
    with pytest.raises(PermissionDenied):
        record_sale("ACC-BIZ-01", "Client", to_paise(1000), "Wrong role biz", actor=parent)

    # Teen cannot call Business or Personal write paths
    with pytest.raises(PermissionDenied):
        add_transaction("ACC-PERS-01", "Teen personal", to_paise(100), "expense", actor=teen)
    with pytest.raises(PermissionDenied):
        record_sale("ACC-BIZ-01", "Client", to_paise(1000), "Teen biz", actor=teen)


def test_teen_cannot_approve_view_queue_or_modify_limits():
    _clear_legacy_auth()
    teen = login_user("aarav", "DemoTeen!2026")

    ok, _, apr_id = request_teen_transaction(
        "ACC-TEEN-01",
        "ACC-PARENT-01",
        to_paise(2400),
        "Over-limit Headphones",
        category="Electronics",
        merchant="Amazon",
        actor=teen,
    )
    assert ok is False

    for fn in (
        lambda: get_pending_approvals("ACC-PARENT-01", actor=teen),
        lambda: review_approval(apr_id, "approved", "Self approve", actor=teen, pin=DEFAULT_PARENT_PIN),
        lambda: update_spending_limit("ACC-TEEN-01", to_paise(50000), actor=teen),
        lambda: update_daily_limit("ACC-TEEN-01", to_paise(50000), actor=teen),
        lambda: update_monthly_limit("ACC-TEEN-01", to_paise(50000), actor=teen),
        lambda: set_category_limit("ACC-TEEN-01", "Electronics", to_paise(50000), actor=teen),
        lambda: update_monthly_allowance("ACC-TEEN-01", to_paise(50000), actor=teen),
        lambda: disburse_allowance("ACC-PARENT-01", "ACC-TEEN-01", to_paise(500), actor=teen),
        lambda: disburse_monthly_allowance("ACC-PARENT-01", "ACC-TEEN-01", actor=teen),
    ):
        with pytest.raises(PermissionDenied):
            fn()


def test_parent_cannot_reach_unlinked_teen():
    _clear_legacy_auth()
    # Create a second teen account & user NOT linked to USR-PARENT in family_links
    with transaction() as conn:
        conn.execute(
            """INSERT INTO accounts
               (id, name, account_type, balance, currency, monthly_allowance, spending_limit, daily_limit, monthly_limit, created_at)
               VALUES ('ACC-TEEN-99', 'Other Family Teen', 'family_teen', 500000, 'INR', 100000, 100000, 200000, 500000, '2026-12-01')"""
        )
        conn.execute(
            """INSERT INTO transactions
               (id, account_id, date, description, amount, category, type, status, created_at)
               VALUES ('TX-OPEN-99', 'ACC-TEEN-99', '2026-12-01 09:00:00', 'Opening Balance', 500000, 'Opening Balance', 'opening', 'completed', '2026-12-01')"""
        )
    create_user(
        username="otherteen",
        email="otherteen@finsphere.demo",
        display_name="Other Teen",
        role="teen",
        password="OtherPassword!1",
        primary_account_id="ACC-TEEN-99",
        user_id="USR-TEEN-99",
    )

    parent = login_user("rajesh", "DemoParent!2026")
    linked = get_linked_teens(actor=parent)
    assert [t["id"] for t in linked] == ["ACC-TEEN-01"]

    with pytest.raises(PermissionDenied):
        get_teen_limit_usage("ACC-TEEN-99", actor=parent)
    with pytest.raises(PermissionDenied):
        update_spending_limit("ACC-TEEN-99", to_paise(1000), actor=parent)
    with pytest.raises(PermissionDenied):
        disburse_allowance("ACC-PARENT-01", "ACC-TEEN-99", to_paise(500), actor=parent)
    with pytest.raises(PermissionDenied):
        get_transactions("ACC-TEEN-99", actor=parent)


def test_parent_approval_requires_pin_and_audits_failed_pin():
    _clear_legacy_auth()
    teen = login_user("aarav", "DemoTeen!2026")
    ok, _, apr_id = request_teen_transaction(
        "ACC-TEEN-01",
        "ACC-PARENT-01",
        to_paise(2100),
        "Smartwatch",
        category="Electronics",
        merchant="Croma",
        actor=teen,
    )
    assert ok is False

    parent = login_user("rajesh", "DemoParent!2026")
    assert parent.pin_verified is False

    # Missing PIN rejected & audited
    with pytest.raises(PermissionDenied, match="PIN"):
        review_approval(apr_id, "approved", "No PIN", actor=parent)

    # Wrong PIN rejected & audited
    with pytest.raises(PermissionDenied, match="Invalid 4-digit parent PIN"):
        review_approval(apr_id, "approved", "Wrong PIN", actor=parent, pin="9999")

    failed_audits = execute_query(
        "SELECT * FROM audit_log WHERE action = 'parent_pin_failed' AND entity_id = ?",
        (parent.user_id,),
    )
    assert len(failed_audits) == 1
    assert failed_audits[0]["actor"] == "parent:rajesh"

    # Valid PIN succeeds and records parent actor in audit_log
    assert review_approval(apr_id, "approved", "Verified OK", actor=parent, pin=DEFAULT_PARENT_PIN) is True
    appr_audits = execute_query(
        "SELECT * FROM audit_log WHERE action = 'review_approval_approved' AND entity_id = ?",
        (apr_id,),
    )
    assert len(appr_audits) == 1
    assert appr_audits[0]["actor"] == "parent:rajesh"
