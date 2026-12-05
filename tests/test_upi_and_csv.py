"""
FinSphere AI - Tests for UPI Payment Initiation, QR Generation,
Manual CSV Bank Statement Import, Deduplication, AI Insights, and v5->v6 Migration.
"""

from datetime import datetime
import sqlite3
from urllib.parse import parse_qs, urlparse
import pytest

from finsphere.database import db
from finsphere.modules.reliability import reconcile
from finsphere.modules.transaction_tracker import (
    CSVValidationError,
    DuplicateCSVImportError,
    detect_csv_columns,
    get_ai_transaction_insights,
    get_csv_import_batches,
    get_monthly_summaries,
    import_csv_transactions,
    preview_csv_statement,
    query_transactions,
)
from finsphere.modules.upi import (
    build_preferred_app_uri,
    build_upi_uri,
    generate_upi_qr_png,
    get_upi_payments,
    initiate_upi_payment,
    validate_vpa,
)


def test_upi_validation_and_uri_generation():
    assert validate_vpa("merchant@upi") == "merchant@upi"
    assert validate_vpa("  arjun.sharma@okicici ") == "arjun.sharma@okicici"

    with pytest.raises(ValueError):
        validate_vpa("not-a-vpa")
    with pytest.raises(ValueError):
        validate_vpa("user@")
    with pytest.raises(ValueError):
        validate_vpa("@upi")

    uri = build_upi_uri(
        recipient_upi_id="merchant@upi",
        recipient_name="Merchant Store",
        amount_paise=10050,
        description="Order Payment",
        reference_id="FSUPI20261205ABC123",
    )
    assert uri.startswith("upi://pay?")
    parsed = urlparse(uri)
    params = parse_qs(parsed.query)
    assert params["pa"] == ["merchant@upi"]
    assert params["pn"] == ["Merchant Store"]
    assert params["am"] == ["100.50"]
    assert params["cu"] == ["INR"]
    assert params["tn"] == ["Order Payment"]
    assert params["tr"] == ["FSUPI20261205ABC123"]

    assert build_preferred_app_uri(uri, "Google Pay").startswith("tez://upi/pay?")
    assert build_preferred_app_uri(uri, "PhonePe").startswith("phonepe://pay?")
    assert build_preferred_app_uri(uri, "Paytm").startswith("paytmmp://pay?")
    assert build_preferred_app_uri(uri, "BHIM").startswith("bhim://upi/pay?")


def test_upi_qr_png_generation():
    uri = build_upi_uri(
        recipient_upi_id="coffee@okhdfcbank",
        recipient_name="Roast Cafe",
        amount_paise=45000,
        description="Coffee & Snacks",
        reference_id="FSUPI20261205QR0001",
    )
    png_bytes = generate_upi_qr_png(uri)
    assert isinstance(png_bytes, bytes)
    assert len(png_bytes) > 200
    assert png_bytes.startswith(b"\x89PNG\r\n\x1a\n")


def test_initiate_upi_payment_pending_preserves_balance_and_idempotency():
    acc_before = db.execute_query("SELECT balance FROM accounts WHERE id = 'ACC-PERS-01'")[0]
    res1 = initiate_upi_payment(
        account_id="ACC-PERS-01",
        recipient_upi_id="vendor@okaxis",
        recipient_name="Fresh Greens",
        amount_paise=75000,
        description="Weekly vegetables",
        preferred_app="Google Pay",
        idempotency_key="upi-test-key-01",
        actor="user",
    )
    res2 = initiate_upi_payment(
        account_id="ACC-PERS-01",
        recipient_upi_id="vendor@okaxis",
        recipient_name="Fresh Greens",
        amount_paise=75000,
        description="Weekly vegetables",
        preferred_app="Google Pay",
        idempotency_key="upi-test-key-01",
        actor="user",
    )
    assert res1["id"] == res2["id"]
    assert res1["reference_id"] == res2["reference_id"]
    assert res1["status"] == "PENDING"
    assert res1["qr_png_bytes"].startswith(b"\x89PNG")

    acc_after = db.execute_query("SELECT balance FROM accounts WHERE id = 'ACC-PERS-01'")[0]
    assert acc_after["balance"] == acc_before["balance"]

    rows = get_upi_payments(account_id="ACC-PERS-01", status="PENDING")
    assert any(r["reference_id"] == res1["reference_id"] for r in rows)

    audit = db.execute_query(
        "SELECT * FROM audit_log WHERE entity = 'upi_payment' AND entity_id = ?",
        (res1["id"],),
    )
    assert len(audit) == 1
    assert reconcile()["mismatches"] == []


def test_csv_column_detection_and_invalid_csv_handling():
    detected = detect_csv_columns(["Txn Date", "Narration", "Debit Amount", "Credit Amount", "Mode"])
    assert detected["date"] == "Txn Date"
    assert detected["description"] == "Narration"
    assert detected["debit"] == "Debit Amount"
    assert detected["credit"] == "Credit Amount"
    assert detected["payment_method"] == "Mode"

    with pytest.raises(CSVValidationError):
        preview_csv_statement(b"", "ACC-PERS-01")

    with pytest.raises(CSVValidationError):
        preview_csv_statement(b"foo,bar\n1,2\n", "ACC-PERS-01")

    bad_rows_csv = (
        "date,description,amount\n"
        "not-a-date,Valid Shop,-100.00\n"
        "2026-12-01,Missing Zero Amt,0\n"
        "2026-12-01,Swiggy Lunch,-350.00\n"
    ).encode("utf-8")
    preview = preview_csv_statement(bad_rows_csv, "ACC-PERS-01")
    assert preview["counts"]["total"] == 3
    assert preview["counts"]["invalid"] == 2
    assert preview["counts"]["new"] == 1


def test_csv_import_categorization_duplicate_and_anomaly_pipeline():
    today_prefix = datetime.now().strftime("%Y-%m-%d")
    yesterday_prefix = datetime.now().strftime("%Y-%m")
    # Build recent baseline + same-day duplicate + huge outlier to exercise AI pipeline
    csv_text = (
        "Transaction Date,Particulars,Debit,Credit,Counterparty,Channel\n"
        f"{today_prefix},Client Bonus Transfer,,20000.00,Acme Corp,NEFT\n"
        f"{yesterday_prefix}-02,Swiggy Biryani Order,450.00,,Swiggy,UPI\n"
        f"{yesterday_prefix}-03,BigBasket Daily Mart,1200.00,,BigBasket,UPI\n"
        f"{yesterday_prefix}-04,BESCOM Electricity Utility,1850.00,,BESCOM,UPI\n"
        f"{today_prefix},Swiggy Biryani Order Again,450.00,,Swiggy,UPI\n"
        f"{today_prefix},Unknown Offshore Wire Luxury Buy,45000.00,,Unknown Offshore,Wire\n"
    ).encode("utf-8")

    acc_before = db.execute_query("SELECT balance FROM accounts WHERE id = 'ACC-PERS-01'")[0]
    res = import_csv_transactions(
        account_id="ACC-PERS-01",
        csv_bytes=csv_text,
        filename="december_statement.csv",
        idempotency_key="csv-pipeline-01",
        actor="user",
    )

    assert res["rows_total"] == 6
    assert res["rows_imported"] == 6
    assert res["rows_invalid"] == 0
    assert len(res["suspicious_ids"]) >= 1

    imported_txs = query_transactions(account_id="ACC-PERS-01", source="csv", limit=20)
    assert len(imported_txs) == 6

    cat_by_desc = {t["description"]: t["category"] for t in imported_txs}
    assert cat_by_desc["Swiggy Biryani Order"] == "Dining & Takeout"
    assert cat_by_desc["BigBasket Daily Mart"] == "Groceries"
    assert cat_by_desc["BESCOM Electricity Utility"] == "Utilities & Bills"

    # Reconcile invariant: accounts.balance MUST equal SUM(completed amounts)
    assert reconcile()["mismatches"] == []

    # Account balance reflects completed CSV rows (credit +20,000 minus completed debits)
    acc_after = db.execute_query("SELECT balance FROM accounts WHERE id = 'ACC-PERS-01'")[0]
    assert acc_after["balance"] != acc_before["balance"]

    batches = get_csv_import_batches(account_id="ACC-PERS-01")
    assert len(batches) == 1
    assert batches[0]["filename"] == "december_statement.csv"

    alerts = db.execute_query(
        "SELECT * FROM ai_alerts WHERE account_id = 'ACC-PERS-01' AND status = 'active'"
    )
    assert any(a["alert_type"] == "suspicious_activity" for a in alerts)


def test_duplicate_csv_file_and_overlapping_statement_dedupe():
    stmt1 = (
        "date,description,amount\n"
        "2026-12-01,Starbucks Coffee,-320.00\n"
        "2026-12-02,Metro Smart Card Topup,-500.00\n"
    ).encode("utf-8")

    first = import_csv_transactions("ACC-PERS-01", stmt1, filename="stmt1.csv", actor="user")
    assert first["rows_imported"] == 2

    # Uploading identical bytes must raise DuplicateCSVImportError
    with pytest.raises(DuplicateCSVImportError):
        import_csv_transactions("ACC-PERS-01", stmt1, filename="stmt1_copy.csv", actor="user")

    # Overlapping export (contains Starbucks row again + 1 brand new row)
    stmt2 = (
        "date,description,amount\n"
        "2026-12-01,Starbucks Coffee,-320.00\n"
        "2026-12-03,Uber Airport Ride,-780.00\n"
    ).encode("utf-8")
    second = import_csv_transactions("ACC-PERS-01", stmt2, filename="stmt2.csv", actor="user")
    assert second["rows_skipped_duplicate"] == 1
    assert second["rows_imported"] == 1
    assert reconcile()["mismatches"] == []


def test_query_transactions_monthly_summaries_and_ai_insights():
    stmt = (
        "date,description,amount,counterparty\n"
        "2026-11-05,Freelance Design Payout,30000.00,DesignCo\n"
        "2026-11-12,Zomato Dinner,-650.00,Zomato\n"
        "2026-12-02,Zomato Dinner Repeat,-650.00,Zomato\n"
    ).encode("utf-8")
    import_csv_transactions("ACC-PERS-01", stmt, filename="insights_stmt.csv", actor="user")

    filtered = query_transactions(account_id="ACC-PERS-01", search="Zomato", source="csv")
    assert len(filtered) == 2

    summaries = get_monthly_summaries("ACC-PERS-01")
    months = {s["month_year"]: s for s in summaries}
    assert "2026-11" in months
    assert months["2026-11"]["income"] >= 3000000

    insights = get_ai_transaction_insights("ACC-PERS-01")
    assert insights["total_income"] > 0
    assert insights["total_expense"] > 0
    assert isinstance(insights["patterns"]["category_breakdown"], dict)
    assert isinstance(insights["recommendations"], list)
    assert isinstance(insights["budget_impacts"], list)
    assert isinstance(insights["forecast_30d"], list)


def test_v5_to_v6_incremental_migration_preserves_existing_data(tmp_path, monkeypatch):
    legacy_db = str(tmp_path / "legacy_v5.db")
    conn = sqlite3.connect(legacy_db)
    conn.executescript(
        """
        CREATE TABLE accounts (
            id TEXT PRIMARY KEY,
            name TEXT NOT NULL,
            account_type TEXT NOT NULL,
            balance INTEGER NOT NULL DEFAULT 0,
            currency TEXT NOT NULL DEFAULT 'INR',
            created_at TEXT NOT NULL
        );
        CREATE TABLE transactions (
            id TEXT PRIMARY KEY,
            account_id TEXT NOT NULL,
            date TEXT NOT NULL,
            description TEXT NOT NULL,
            amount INTEGER NOT NULL,
            category TEXT NOT NULL,
            type TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'completed',
            counterparty TEXT,
            payment_method TEXT,
            is_suspicious INTEGER DEFAULT 0,
            is_duplicate INTEGER DEFAULT 0,
            approval_id TEXT,
            idempotency_key TEXT UNIQUE,
            reversal_of TEXT,
            created_at TEXT NOT NULL
        );
        PRAGMA user_version = 5;
        """
    )
    conn.execute(
        "INSERT INTO accounts VALUES ('ACC-PERS-01', 'Legacy User', 'personal', 100000, 'INR', '2026-01-01')"
    )
    conn.execute(
        "INSERT INTO transactions VALUES ('TX-LEGACY-1', 'ACC-PERS-01', '2026-01-01 09:00:00', 'Opening', 100000, 'Opening', 'opening', 'completed', 'Self', 'Ledger', 0, 0, NULL, NULL, NULL, '2026-01-01')"
    )
    conn.commit()
    conn.close()

    monkeypatch.setenv("FINSPHERE_DB_PATH", legacy_db)
    db.set_db_path(legacy_db)
    db.init_db(force_recreate=False, db_path=legacy_db)

    # Pre-existing data preserved AND v6 tables/columns added!
    legacy_tx = db.execute_query("SELECT * FROM transactions WHERE id = 'TX-LEGACY-1'")
    assert len(legacy_tx) == 1
    assert legacy_tx[0]["source"] == "manual"
    version_check = sqlite3.connect(legacy_db).execute("PRAGMA user_version").fetchone()[0]
    assert version_check == db.SCHEMA_VERSION

    tables = {
        r["name"]
        for r in db.execute_query("SELECT name FROM sqlite_master WHERE type = 'table'")
    }
    assert "upi_payments" in tables
    assert "csv_import_batches" in tables
