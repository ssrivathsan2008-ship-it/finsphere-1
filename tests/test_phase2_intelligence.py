"""
Phase 2 Intelligence Fixes Acceptance Tests:
- Whole-token-first categorizer + 5+ char fallback + learned_rules override
- Zero-filled gapped-day forecasting, weekly seasonality, scheduled receivables/payables, shortfall detection
- Unified duplicate/anomaly/budget pipeline across personal, family, and business accounts
- Flagged duplicates (Dismiss -> completed, Confirm -> reversal)
- Leave-one-out Z-score anomaly detection on write
- Query-computed budgets for all accounts with 80%/100% deduplicated alerts
- Auto-overdue invoice transition on read
"""

from datetime import datetime, timedelta

from finsphere.database.db import execute_query
from finsphere.modules.ai_engine import (
    detect_anomalies,
    detect_shortfall,
    forecast_cash_flow,
    intelligent_categorize,
    learn_categorization_rule,
)
from finsphere.modules.business import (
    create_invoice,
    get_cash_flow_metrics,
    get_invoices,
    record_inventory_expense,
)
from finsphere.modules.family import request_teen_transaction
from finsphere.modules.personal import add_transaction, get_budgets, reverse_transaction, set_budget
from finsphere.modules.pipeline import confirm_duplicate, correct_transaction_category, dismiss_duplicate
from finsphere.money import to_paise
from tests.test_phase1_integrity import assert_all_accounts_balanced


def test_categorizer_short_keyword_false_positives_and_learned_rules():
    cat1, _ = intelligent_categorize("Cola and chips")
    assert cat1 != "Transportation"

    cat2, _ = intelligent_categorize("Barber haircut")
    assert cat2 != "Dining & Takeout"

    # 5+ char keyword substring fallback still works
    cat3, _ = intelligent_categorize("Fresh Grocerymart Basket")
    assert cat3 == "Groceries"

    # Learned rule from correction is checked first
    learn_categorization_rule("Blue Tokai", "Dining & Takeout")
    cat4, conf4 = intelligent_categorize("Blue Tokai Morning Pour Over", "Blue Tokai")
    assert cat4 == "Dining & Takeout"
    assert conf4 >= 0.95

    # User correction on a transaction posts reversal + replacement and updates learned_rules
    tx = add_transaction("ACC-PERS-01", "Local Artisan Shop", to_paise(400), "expense")
    assert tx["category"] == "Miscellaneous"
    corr = correct_transaction_category(tx["id"], "Shopping", pattern="Local Artisan Shop")
    assert corr["new_category"] == "Shopping"

    cat5, _ = intelligent_categorize("Local Artisan Shop")
    assert cat5 == "Shopping"
    assert_all_accounts_balanced()


def test_forecast_handles_gaps_seasonality_and_shortfall():
    # Known gapped dataset: +10,000 paise on day 1 and day 10 (8 zero days between!)
    # Naive non-zero-filled average would be +10,000/day; zero-filled mean is +2,000/day.
    gapped = [
        ("2026-01-01", to_paise(100)),
        ("2026-01-10", to_paise(100)),
    ]
    fc_gapped = forecast_cash_flow(gapped, current_balance=to_paise(1000), days_ahead=5)
    assert len(fc_gapped) == 5
    # With zero-filling, daily average is ~20 INR/day, so 5 days won't jump by 500 INR
    assert fc_gapped[-1]["projected_balance"] < to_paise(1250)
    assert fc_gapped[0]["upper_bound"] >= fc_gapped[0]["projected_balance"] >= fc_gapped[0]["lower_bound"]

    # Weekly seasonality test: 14 days where Mondays (2026-01-05, 2026-01-12) have +500 INR and others 0
    seasonal_hist = []
    start = datetime(2026, 1, 5)  # Monday
    for i in range(14):
        d = start + timedelta(days=i)
        amt = to_paise(500) if d.weekday() == 0 else 0
        seasonal_hist.append((d.strftime("%Y-%m-%d"), amt))
    fc_seasonal = forecast_cash_flow(seasonal_hist, current_balance=to_paise(1000), days_ahead=7)
    # Next Monday is day 2 (2026-01-19 + 1? end_dt = 2026-01-18 Sunday -> day 1 is Monday 2026-01-19)
    monday_flow = fc_seasonal[0]["projected_daily_flow"]
    tuesday_flow = fc_seasonal[1]["projected_daily_flow"]
    assert monday_flow > tuesday_flow

    # Shortfall detection with known scheduled payable & fixing unpaid receivable
    stable_hist = [(f"2026-02-{d:02d}", 0) for d in range(1, 15)]
    scheduled_invoices = [
        {
            "id": "INV-PAY-TEST",
            "invoice_number": "BILL-BIG-1",
            "type": "payable",
            "status": "pending",
            "amount": to_paise(1500),
            "due_date": "2026-02-18",  # Day 4 after 2026-02-14
        },
        {
            "id": "INV-REC-FIX",
            "invoice_number": "INV-FIX-1",
            "type": "receivable",
            "status": "overdue",
            "amount": to_paise(1000),
            "due_date": "2026-02-10",
        },
    ]
    fc_short = forecast_cash_flow(
        stable_hist,
        current_balance=to_paise(1000),
        days_ahead=10,
        scheduled_flows=scheduled_invoices,
        as_of_date="2026-02-14",
    )
    shortfall = detect_shortfall(fc_short, scheduled_invoices)
    assert shortfall is not None
    assert shortfall["date"] == "2026-02-18"
    assert shortfall["shortfall_amount"] == to_paise(500)
    assert any(inv["id"] == "INV-REC-FIX" for inv in shortfall["recommended_invoices"])
    assert shortfall["covered"] is True


def test_duplicate_flagged_dismiss_and_confirm_flows():
    bal_start = execute_query("SELECT balance FROM accounts WHERE id = 'ACC-PERS-01'")[0]["balance"]
    now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

    tx1 = add_transaction(
        "ACC-PERS-01",
        "Spotify Duo Subscription",
        to_paise(199),
        "expense",
        category="Entertainment",
        counterparty="Spotify",
        tx_date=now_str,
    )
    assert tx1["status"] == "completed"
    assert tx1["is_duplicate"] == 0

    # Second identical charge within 48h must be saved as 'flagged' without changing balance
    tx2 = add_transaction(
        "ACC-PERS-01",
        "Spotify Duo Subscription",
        to_paise(199),
        "expense",
        category="Entertainment",
        counterparty="Spotify",
        tx_date=now_str,
    )
    assert tx2["status"] == "flagged"
    assert tx2["is_duplicate"] == 1
    bal_after_flagged = execute_query("SELECT balance FROM accounts WHERE id = 'ACC-PERS-01'")[0]["balance"]
    assert bal_after_flagged == bal_start - to_paise(199)
    assert_all_accounts_balanced()

    # Dismissing restores to 'completed' and deducts balance
    dismiss_duplicate(tx2["id"])
    row2 = execute_query("SELECT status FROM transactions WHERE id = ?", (tx2["id"],))[0]
    assert row2["status"] == "completed"
    bal_after_dismiss = execute_query("SELECT balance FROM accounts WHERE id = 'ACC-PERS-01'")[0]["balance"]
    assert bal_after_dismiss == bal_start - to_paise(398)
    assert_all_accounts_balanced()

    # Confirming a third duplicate posts a reversal row and keeps balance unchanged
    tx3 = add_transaction(
        "ACC-PERS-01",
        "Spotify Duo Subscription",
        to_paise(199),
        "expense",
        category="Entertainment",
        counterparty="Spotify",
        tx_date=now_str,
    )
    assert tx3["status"] == "flagged"
    conf = confirm_duplicate(tx3["id"])
    rev_rows = execute_query("SELECT * FROM transactions WHERE reversal_of = ?", (tx3["id"],))
    assert len(rev_rows) == 1
    assert rev_rows[0]["id"] == conf["reversal_tx_id"]
    bal_after_confirm = execute_query("SELECT balance FROM accounts WHERE id = 'ACC-PERS-01'")[0]["balance"]
    assert bal_after_confirm == bal_after_dismiss
    assert_all_accounts_balanced()


def test_leave_one_out_anomaly_and_write_pipeline_across_accounts():
    # Construct 5 transactions where naive Z-score < 2.0 (1.79) because outlier inflates std_dev,
    # but Leave-One-Out Z-score catches it cleanly!
    synthetic = [
        {"id": f"T{i}", "date": "2026-02-01 12:00:00", "description": "Coffee", "counterparty": "Cafe", "amount": -to_paise(100), "status": "completed", "type": "expense"}
        for i in range(4)
    ] + [
        {"id": "T_OUT", "date": "2026-02-02 12:00:00", "description": "Laptop Purchase", "counterparty": "Store", "amount": -to_paise(10000), "status": "completed", "type": "expense"}
    ]
    anomalies = detect_anomalies(synthetic)
    assert len(anomalies) == 1
    assert anomalies[0]["transaction"]["id"] == "T_OUT"

    # Pipeline runs on business account too (high-risk keyword triggers suspicious_activity alert on write)
    tx_biz_id = record_inventory_expense(
        "ACC-BIZ-01",
        "Crypto Mining Hardware",
        "Hardware",
        1,
        to_paise(1000),
        "Unknown Offshore Vendor",
    )
    tx_biz = execute_query("SELECT * FROM transactions WHERE id = ?", (tx_biz_id,))[0]
    assert tx_biz["is_suspicious"] == 1
    alerts = execute_query(
        "SELECT * FROM ai_alerts WHERE account_id = 'ACC-BIZ-01' AND related_id = ? AND alert_type = 'suspicious_activity'",
        (tx_biz_id,),
    )
    assert len(alerts) == 1

    # Pipeline runs on teen account too
    ok, _, tx_teen_id = request_teen_transaction(
        "ACC-TEEN-01",
        "ACC-PARENT-01",
        to_paise(300),
        "Unknown P2P Transfer",
        category="Shopping",
        counterparty="Unknown",
    )
    assert ok is True
    teen_alerts = execute_query(
        "SELECT * FROM ai_alerts WHERE account_id = 'ACC-TEEN-01' AND related_id = ? AND alert_type = 'suspicious_activity'",
        (tx_teen_id,),
    )
    assert len(teen_alerts) == 1
    assert_all_accounts_balanced()


def test_budgets_computed_by_query_all_accounts_and_80_100_alerts():
    month = datetime.now().strftime("%Y-%m")
    # Set budget on Teen account (not personal!) to prove query works on all accounts
    budget_id = set_budget("ACC-TEEN-01", "Education", to_paise(1000), month_year=month)

    # Spend 850 INR (85%) -> medium 80%+ alert
    ok1, _, tx_id = request_teen_transaction(
        "ACC-TEEN-01", "ACC-PARENT-01", to_paise(850), "Study Guide", category="Education"
    )
    assert ok1 is True

    budgets = get_budgets("ACC-TEEN-01", month_year=month)
    edu = next(b for b in budgets if b["category"] == "Education")
    assert edu["spent_amount"] == to_paise(850)

    alerts_80 = execute_query(
        "SELECT * FROM ai_alerts WHERE account_id = 'ACC-TEEN-01' AND alert_type = 'budget_overrun' AND related_id = ?",
        (budget_id,),
    )
    assert len(alerts_80) == 1
    assert alerts_80[0]["severity"] == "medium"

    # Spend another 200 INR (total 1050 INR -> 105%) -> upgrades/dedupes to high severity, still 1 alert row
    ok2, _, _ = request_teen_transaction(
        "ACC-TEEN-01", "ACC-PARENT-01", to_paise(200), "Notebook Pack", category="Education"
    )
    assert ok2 is True
    budgets_after = get_budgets("ACC-TEEN-01", month_year=month)
    edu_after = next(b for b in budgets_after if b["category"] == "Education")
    assert edu_after["spent_amount"] == to_paise(1050)

    alerts_100 = execute_query(
        "SELECT * FROM ai_alerts WHERE account_id = 'ACC-TEEN-01' AND alert_type = 'budget_overrun' AND related_id = ?",
        (budget_id,),
    )
    assert len(alerts_100) == 1
    assert alerts_100[0]["severity"] == "high"

    # Reversing tx_id reduces computed budget spent without touching stored counters
    reverse_transaction(tx_id, reason="Returned book")
    budgets_rev = get_budgets("ACC-TEEN-01", month_year=month)
    edu_rev = next(b for b in budgets_rev if b["category"] == "Education")
    assert edu_rev["spent_amount"] == to_paise(200)
    assert_all_accounts_balanced()


def test_invoices_auto_mark_overdue_on_read():
    past_due = (datetime.now() - timedelta(days=3)).strftime("%Y-%m-%d")
    inv_id = create_invoice(
        "ACC-BIZ-01",
        "INV-PAST-999",
        "Late Client Ltd",
        to_paise(50000),
        past_due,
        inv_type="receivable",
    )
    raw = execute_query("SELECT status FROM business_invoices WHERE id = ?", (inv_id,))[0]
    assert raw["status"] == "pending"

    invoices = get_invoices("ACC-BIZ-01")
    updated = next(i for i in invoices if i["id"] == inv_id)
    assert updated["status"] == "overdue"

    # Cash flow metrics also exposes shortfall field
    metrics = get_cash_flow_metrics("ACC-BIZ-01")
    assert "shortfall" in metrics
    assert_all_accounts_balanced()
