"""
Stage 3 Acceptance Tests: Shortfall Warnings, Budget Pace, Parent Teen-Limit Alerts,
Notification Feed Deduplication, Overdue Reminder Drafting, and Disabled-by-Default SMTP.
"""

from datetime import datetime
import pytest

from finsphere.database.db import execute_query, transaction
from finsphere.exceptions import PermissionDenied
from finsphere.modules.auth import login_user, set_active_actor, set_active_auth
from finsphere.modules.business import create_invoice
from finsphere.modules.family import disburse_allowance, request_teen_transaction, update_daily_limit, update_spending_limit
from finsphere.modules.notifications import (
    draft_overdue_reminder,
    get_notifications,
    get_unread_notification_count,
    is_smtp_enabled,
    mark_all_notifications_read,
    mark_notification_read,
    run_daily_checks,
    send_reminder_email,
)
from finsphere.modules.personal import add_transaction, set_budget
from finsphere.money import to_paise


def _make_clean_biz_dataset(as_of_date: str = "2026-12-10"):
    with transaction() as conn:
        conn.execute(
            """INSERT INTO accounts
               (id, name, account_type, balance, currency, created_at)
               VALUES ('ACC-BIZ-TEST', 'Known Dataset Biz', 'business', ?, 'INR', ?)""",
            (to_paise(10000), as_of_date),
        )
        conn.execute(
            """INSERT INTO transactions
               (id, account_id, date, description, amount, category, type, status, created_at)
               VALUES ('TX-OPEN-BIZT', 'ACC-BIZ-TEST', ?, 'Opening Balance', ?, 'Opening Balance', 'opening', 'completed', ?)""",
            (f"{as_of_date} 08:00:00", to_paise(10000), as_of_date),
        )
        # Invoices:
        # 1) Payable of 25,000 INR due on 2026-12-13 -> balance dips from +10,000 to -15,000 on 2026-12-13
        conn.execute(
            """INSERT INTO business_invoices
               (id, account_id, invoice_number, client_name, amount, due_date, issue_date, status, type, description)
               VALUES ('INV-T-PAY', 'ACC-BIZ-TEST', 'BILL-KNOWN-01', 'Cloud Host Co', ?, '2026-12-13', '2026-12-01', 'pending', 'payable', 'Server bill')""",
            (to_paise(25000),),
        )
        # 2) Overdue receivable of 8,000 INR (due 2026-12-05)
        conn.execute(
            """INSERT INTO business_invoices
               (id, account_id, invoice_number, client_name, amount, due_date, issue_date, status, type, description)
               VALUES ('INV-T-OVER', 'ACC-BIZ-TEST', 'INV-OVERDUE-88', 'Alpha Labs', ?, '2026-12-05', '2026-11-20', 'pending', 'receivable', 'API setup')""",
            (to_paise(8000),),
        )
        # 3) Future receivable of 20,000 INR (due 2026-12-18) that closes the 15,000 gap
        conn.execute(
            """INSERT INTO business_invoices
               (id, account_id, invoice_number, client_name, amount, due_date, issue_date, status, type, description)
               VALUES ('INV-T-REC', 'ACC-BIZ-TEST', 'INV-CLOSE-99', 'Beta Corp', ?, '2026-12-18', '2026-12-01', 'pending', 'receivable', 'Retainer')""",
            (to_paise(20000),),
        )


def test_known_dataset_shortfall_date_closing_invoices_and_deduplication():
    as_of = "2026-12-10"
    _make_clean_biz_dataset(as_of)

    first = run_daily_checks(as_of_date=as_of)
    assert first["cached"] is False
    assert first["shortfall_notifications"] >= 1

    notifs = execute_query(
        "SELECT * FROM notifications WHERE account_id = 'ACC-BIZ-TEST' AND category = 'shortfall'"
    )
    assert len(notifs) == 1
    msg = notifs[0]["message"]
    assert "2026-12-13" in msg
    assert "Cash dips below ₹0 on 2026-12-13 unless" in msg
    assert "INV-CLOSE-99" in msg
    assert "INV-OVERDUE-88" in msg

    # Second run same day is cached AND bypass run still deduplicates alerts/notifications
    second = run_daily_checks(as_of_date=as_of)
    assert second["cached"] is True
    bypass = run_daily_checks(as_of_date=as_of, bypass_daily_cache=True)
    assert bypass["cached"] is False

    notifs_after = execute_query(
        "SELECT * FROM notifications WHERE account_id = 'ACC-BIZ-TEST' AND category = 'shortfall'"
    )
    assert len(notifs_after) == 1
    alerts_after = execute_query(
        "SELECT * FROM ai_alerts WHERE account_id = 'ACC-BIZ-TEST' AND alert_type = 'cash_flow_warning'"
    )
    assert len(alerts_after) == 1


def test_budget_pace_alert_run_out_date_and_dedup():
    as_of = "2026-12-10"
    set_budget("ACC-PERS-01", "Dining", to_paise(10000), month_year="2026-12")
    # Spend 6,000 across first 10 days -> ₹600/day pace -> remaining 4,000 runs out in ceil(4000/600)=7 days -> 2026-12-17
    add_transaction(
        "ACC-PERS-01",
        "Team Lunch",
        to_paise(6000),
        "expense",
        category="Dining",
        tx_date="2026-12-08 13:00:00",
    )

    run_daily_checks(as_of_date=as_of, bypass_daily_cache=True)
    run_daily_checks(as_of_date=as_of, bypass_daily_cache=True)

    rows = execute_query(
        """SELECT * FROM notifications
           WHERE account_id = 'ACC-PERS-01' AND category = 'budget_pace' AND title LIKE '%Dining%'"""
    )
    assert len(rows) == 1
    assert "At this pace Dining runs out on 2026-12-17" in rows[0]["message"]


def test_parent_teen_limit_proximity_alert_and_unread_feed():
    # Give teen balance and trigger >=80% monthly limit usage
    today_str = datetime.now().strftime("%Y-%m-%d")
    disburse_allowance("ACC-PARENT-01", "ACC-TEEN-01", to_paise(15000))
    update_spending_limit("ACC-TEEN-01", to_paise(10000))
    update_daily_limit("ACC-TEEN-01", to_paise(10000))

    # Spend 8,200 this month so current-month spend reaches 82% (>= 80% threshold regardless of calendar day)
    ok, _, _ = request_teen_transaction(
        "ACC-TEEN-01",
        "ACC-PARENT-01",
        to_paise(8200),
        "Coding Bootcamp",
        category="Education",
        merchant="CodeSchool",
    )
    assert ok is True

    run_daily_checks(as_of_date=today_str, bypass_daily_cache=True)

    set_active_auth(None)
    parent = login_user("rajesh", "DemoParent!2026")
    teen = login_user("aarav", "DemoTeen!2026")

    parent_notifs = get_notifications(actor=parent, unread_only=True)
    teen_lim_notifs = [n for n in parent_notifs if n["category"] == "teen_limit"]
    assert len(teen_lim_notifs) >= 1
    assert get_unread_notification_count(actor=parent) >= 1

    # Teen cannot view or mark parent notifications as read
    teen_notifs = get_notifications(actor=teen)
    assert all(n["user_id"] != parent.user_id for n in teen_notifs)
    with pytest.raises(PermissionDenied):
        mark_notification_read(teen_lim_notifs[0]["id"], actor=teen)

    # Parent marks read and unread count drops cleanly
    mark_all_notifications_read(actor=parent)
    assert get_unread_notification_count(actor=parent) == 0


def test_overdue_invoice_draft_reminder_and_smtp_disabled_by_default():
    set_active_auth(None)
    biz = login_user("nexar", "DemoBiz!2026")

    draft = draft_overdue_reminder("INV-REC-102", actor=biz, as_of_date=datetime.now().strftime("%Y-%m-%d"))
    assert "INV-2026-090" in draft["subject"]
    assert "Zenith Bio Labs" in draft["body"]
    assert "₹85,000.00" in draft["body"]

    # SMTP must be disabled by default and refuse sending
    assert is_smtp_enabled() is False
    with pytest.raises(PermissionDenied, match="disabled"):
        send_reminder_email("client@example.com", draft["subject"], draft["body"], actor=biz)

    # Wrong role cannot draft business invoice reminder
    ind = login_user("alex", "DemoInd!2026")
    with pytest.raises(PermissionDenied):
        draft_overdue_reminder("INV-REC-102", actor=ind)
