"""
Migrated Core Module Tests (formerly test_backend.py) + Money Utility Tests.
"""

from finsphere.database.db import execute_query
from finsphere.modules.ai_engine import (
    analyze_spending_patterns,
    detect_anomalies,
    detect_duplicates,
    generate_financial_recommendations,
    intelligent_categorize,
)
from finsphere.modules.business import (
    get_cash_flow_metrics,
    get_inventory_items,
    get_invoices,
)
from finsphere.modules.family import (
    get_pending_approvals,
    request_teen_transaction,
    review_approval,
)
from finsphere.modules.personal import get_personal_analytics
from finsphere.money import fmt_inr, from_paise, to_paise


def _assert_all_balances_match_ledger():
    accounts = execute_query("SELECT id, balance FROM accounts")
    for acc in accounts:
        rows = execute_query(
            "SELECT COALESCE(SUM(amount), 0) AS ledger_sum FROM transactions WHERE account_id = ? AND status = 'completed'",
            (acc["id"],),
        )
        assert acc["balance"] == rows[0]["ledger_sum"], (
            f"Balance mismatch for {acc['id']}: account={acc['balance']}, ledger={rows[0]['ledger_sum']}"
        )


def test_money_utilities():
    assert to_paise(100) == 10000
    assert to_paise("123.45") == 12345
    assert to_paise(0.1 + 0.2) == 30
    assert from_paise(12345) == 123.45
    assert fmt_inr(123456) == "₹1,234.56"
    assert fmt_inr(-50000) == "-₹500.00"
    assert fmt_inr(50000, show_sign=True) == "+₹500.00"


def test_ai_categorization():
    cat1, conf1 = intelligent_categorize("Starbucks Cold Brew Coffee")
    assert cat1 == "Dining & Takeout"
    assert conf1 > 0.5

    cat2, _ = intelligent_categorize("Uber Ride to Airport Terminal")
    assert cat2 == "Transportation"

    cat3, _ = intelligent_categorize("Pharmacy purchase - Paracetamol pills")
    assert cat3 == "Healthcare"


def test_ai_duplicate_and_anomaly_detection():
    personal_txs = execute_query("SELECT * FROM transactions WHERE account_id = 'ACC-PERS-01'")
    dups = detect_duplicates(personal_txs)
    assert len(dups) >= 1

    anomalies = detect_anomalies(personal_txs)
    assert len(anomalies) >= 1
    assert any("CryptoX" in a["transaction"]["description"] for a in anomalies)


def test_recommendations_and_patterns():
    analytics = get_personal_analytics("ACC-PERS-01")
    pers_txs = execute_query("SELECT * FROM transactions WHERE account_id = 'ACC-PERS-01'")
    patterns = analyze_spending_patterns(pers_txs)
    assert patterns["total_expense"] > 0

    recs = generate_financial_recommendations(
        analytics["total_income"],
        analytics["total_expense"],
        analytics["category_spending"],
        to_paise(145000),
    )
    assert len(recs) >= 2


def test_family_workflow_migrated():
    ok1, _, _ = request_teen_transaction("ACC-TEEN-01", "ACC-PARENT-01", to_paise(350), "School Notebooks")
    assert ok1 is True

    ok2, _, apr_id = request_teen_transaction(
        "ACC-TEEN-01", "ACC-PARENT-01", to_paise(2400), "Mechanical Gaming Keyboard"
    )
    assert ok2 is False
    approvals = get_pending_approvals("ACC-PARENT-01")
    assert any(a["id"] == apr_id for a in approvals)

    approved = review_approval(apr_id, "approved", "Approved by parent.")
    assert approved is True
    _assert_all_balances_match_ledger()


def test_business_cash_flow_inventory_and_invoices():
    biz_metrics = get_cash_flow_metrics("ACC-BIZ-01")
    assert len(biz_metrics["forecast_30d"]) == 30
    assert "upper_bound" in biz_metrics["forecast_30d"][0]
    assert "lower_bound" in biz_metrics["forecast_30d"][0]
    assert isinstance(biz_metrics["current_balance"], int)

    inv_items = get_inventory_items("ACC-BIZ-01")
    assert len(inv_items) >= 5

    invoices = get_invoices("ACC-BIZ-01")
    assert len(invoices) >= 5
    _assert_all_balances_match_ledger()
