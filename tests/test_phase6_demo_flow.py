"""
Phase 6 End-to-End Demo Flow & First-Run Seed Verification Tests.
"""

from datetime import datetime, timedelta
from pathlib import Path

from finsphere.database import db
from finsphere.database.db import execute_query
from finsphere.modules.auth import DEFAULT_PARENT_PIN, authenticate_profile
from finsphere.modules.business import create_invoice, get_cash_flow_metrics
from finsphere.modules.family import disburse_monthly_allowance, request_teen_transaction, review_approval
from finsphere.modules.personal import add_transaction
from finsphere.modules.pipeline import confirm_duplicate
from finsphere.modules.reliability import reconcile, retry_failed, simulate_failure
from finsphere.money import to_paise


def test_first_run_creates_db_from_seed(tmp_path):
    fresh_path = str(tmp_path / "first_run.db")
    assert not Path(fresh_path).exists()
    db.init_db(force_recreate=False, db_path=fresh_path)
    assert Path(fresh_path).exists()
    accounts = execute_query("SELECT * FROM accounts")
    assert len(accounts) == 4
    report = reconcile()
    assert report["healthy"] is True
    assert report["mismatch_count"] == 0


def test_end_to_end_demo_flow_and_reconcile():
    # 1. Add a transaction (auto-categorized)
    tx1 = add_transaction(
        "ACC-PERS-01",
        "Swiggy Lunch Bowl",
        to_paise(320),
        "expense",
        counterparty="Swiggy",
    )
    assert tx1["category"] == "Dining & Takeout"
    assert tx1["status"] == "completed"

    # 2. Duplicate flagged -> confirm posts reversal
    tx2 = add_transaction(
        "ACC-PERS-01",
        "Swiggy Lunch Bowl",
        to_paise(320),
        "expense",
        counterparty="Swiggy",
    )
    assert tx2["status"] == "flagged"
    assert tx2["is_duplicate"] == 1
    confirm_duplicate(tx2["id"])

    # 3. Teen over-limit approval (disburse monthly allowance, then teen spends > 1500, parent approves)
    authenticate_profile("parent", DEFAULT_PARENT_PIN)
    disburse_monthly_allowance("ACC-PARENT-01", "ACC-TEEN-01")
    ok, _, apr_id = request_teen_transaction(
        "ACC-TEEN-01",
        "ACC-PARENT-01",
        to_paise(2400),
        "Mechanical Gaming Keyboard",
        category="Electronics",
        merchant="Amazon India",
    )
    assert ok is False
    assert review_approval(apr_id, "approved", "Approved for coding setup") is True

    # 4. Business shortfall banner triggered by near-term large payable
    due_soon = (datetime.now() + timedelta(days=3)).strftime("%Y-%m-%d")
    create_invoice(
        "ACC-BIZ-01",
        "BILL-DEMO-999",
        "Cloud GPU Cluster Bill",
        to_paise(500000),
        due_soon,
        inv_type="payable",
        description="Annual compute cluster reservation",
    )
    metrics = get_cash_flow_metrics("ACC-BIZ-01")
    assert metrics["shortfall"] is not None
    assert metrics["shortfall"]["shortfall_amount"] > 0
    assert len(metrics["shortfall"]["recommended_invoices"]) >= 1

    # 5. Injected payment failure recovers cleanly
    sim = simulate_failure("timeout", account_id="ACC-BIZ-01", amount=-to_paise(1250))
    assert sim["status"] == "failed"
    retry_res = retry_failed(payment_id=sim["payment_id"], force_ready=True)
    assert sim["payment_id"] in retry_res["succeeded"]

    # 6. Ledger verified: 0 mismatches
    final_report = reconcile()
    assert final_report["healthy"] is True
    assert final_report["mismatch_count"] == 0
    assert final_report["stuck_pending_count"] == 0
