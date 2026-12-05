"""
FinSphere AI - Comprehensive Demonstration Seed Data Generator
Populates realistic financial data across Personal, Family, and Business domains.
All monetary values are stored as INTEGER paise (1 INR = 100 paise), and every
account's balance equals the exact sum of its completed ledger rows.
"""

import random
import sqlite3
from datetime import datetime, timedelta

from finsphere.database.db import log_audit
from finsphere.modules.auth import (
    DEFAULT_PARENT_PIN,
    DEFAULT_TEEN_PIN,
    DEMO_USERS_SEED,
    hash_password,
    hash_pin,
)
from finsphere.money import to_paise


def populate_seed_data(conn: sqlite3.Connection) -> None:
    cursor = conn.cursor()
    now = datetime.now()
    current_month = now.strftime("%Y-%m")
    rng = random.Random(42)

    # 1. Accounts (target balances in paise)
    target_balances = {
        "ACC-PERS-01": to_paise(84500),
        "ACC-PARENT-01": to_paise(195000),
        "ACC-TEEN-01": to_paise(3450),
        "ACC-BIZ-01": to_paise(425800),
    }

    accounts = [
        ("ACC-PERS-01", "Alex Morgan (Personal)", "personal", target_balances["ACC-PERS-01"], "INR", 0, to_paise(50000), 0, 0, None, (now - timedelta(days=180)).isoformat()),
        ("ACC-PARENT-01", "Rajesh Sharma (Parent)", "family_parent", target_balances["ACC-PARENT-01"], "INR", 0, to_paise(100000), 0, 0, None, (now - timedelta(days=240)).isoformat()),
        ("ACC-TEEN-01", "Aarav Sharma (Teenager)", "family_teen", target_balances["ACC-TEEN-01"], "INR", to_paise(5000), to_paise(1500), to_paise(3000), to_paise(10000), None, (now - timedelta(days=120)).isoformat()),
        ("ACC-BIZ-01", "Nexar Tech Solutions (Business)", "business", target_balances["ACC-BIZ-01"], "INR", 0, to_paise(250000), 0, 0, None, (now - timedelta(days=365)).isoformat()),
    ]
    cursor.executemany(
        """INSERT INTO accounts
           (id, name, account_type, balance, currency, monthly_allowance, spending_limit, daily_limit, monthly_limit, last_disbursed_month, created_at)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        accounts,
    )

    # 1b. Profiles (salted PBKDF2 4-digit PINs: Parent=1234, Teen=0000)
    p_hash, p_salt = hash_pin(DEFAULT_PARENT_PIN)
    t_hash, t_salt = hash_pin(DEFAULT_TEEN_PIN)
    profiles = [
        ("PROF-PARENT", "ACC-PARENT-01", "parent", "Rajesh Sharma (Parent)", p_hash, p_salt, now.isoformat()),
        ("PROF-TEEN", "ACC-TEEN-01", "teen", "Aarav Sharma (Teen)", t_hash, t_salt, now.isoformat()),
    ]
    cursor.executemany(
        """INSERT INTO profiles (id, account_id, role, display_name, pin_hash, pin_salt, created_at)
           VALUES (?, ?, ?, ?, ?, ?, ?)""",
        profiles,
    )

    # 1b-2. Stage 2 Demo Users (one per role, bcrypt passwords) & family_links
    demo_users = [
        (
            u["id"],
            u["username"],
            u["email"],
            u["display_name"],
            u["role"],
            hash_password(u["password"]),
            u["primary_account_id"],
            0,
            None,
            now.isoformat(),
        )
        for u in DEMO_USERS_SEED
    ]
    cursor.executemany(
        """INSERT INTO app_users
           (id, username, email, display_name, role, password_hash, primary_account_id,
            failed_login_attempts, locked_until, created_at)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        demo_users,
    )
    cursor.execute(
        """INSERT INTO family_links
           (id, parent_user_id, teen_user_id, parent_account_id, teen_account_id, created_at)
           VALUES (?, 'USR-PARENT', 'USR-TEEN', 'ACC-PARENT-01', 'ACC-TEEN-01', ?)""",
        ("FLINK-01", now.isoformat()),
    )

    # 1c. Teen Category Limits
    cat_limits = [
        ("CLIM-01", "ACC-TEEN-01", "Entertainment", to_paise(2000), now.isoformat()),
        ("CLIM-02", "ACC-TEEN-01", "Electronics", to_paise(2000), now.isoformat()),
        ("CLIM-03", "ACC-TEEN-01", "Shopping", to_paise(3000), now.isoformat()),
    ]
    cursor.executemany(
        "INSERT INTO category_limits (id, account_id, category, monthly_cap, updated_at) VALUES (?, ?, ?, ?, ?)",
        cat_limits,
    )

    # 2. Budgets for Personal (Current Month)
    budgets = [
        ("B-PERS-01", "ACC-PERS-01", "Groceries", current_month, to_paise(18000), to_paise(14200)),
        ("B-PERS-02", "ACC-PERS-01", "Rent & Housing", current_month, to_paise(28000), to_paise(28000)),
        ("B-PERS-03", "ACC-PERS-01", "Dining & Takeout", current_month, to_paise(9000), to_paise(10450)),
        ("B-PERS-04", "ACC-PERS-01", "Utilities & Bills", current_month, to_paise(6500), to_paise(4800)),
        ("B-PERS-05", "ACC-PERS-01", "Entertainment", current_month, to_paise(5000), to_paise(3200)),
        ("B-PERS-06", "ACC-PERS-01", "Transportation", current_month, to_paise(7000), to_paise(5600)),
        ("B-PERS-07", "ACC-PERS-01", "Shopping", current_month, to_paise(8000), to_paise(4500)),
    ]
    cursor.executemany(
        """INSERT INTO budgets (id, account_id, category, month_year, allocated_amount, spent_amount)
           VALUES (?, ?, ?, ?, ?, ?)""",
        budgets,
    )

    # 3. Savings Goals
    savings_goals = [
        ("G-01", "ACC-PERS-01", "Emergency Reserve Fund", to_paise(200000), to_paise(145000), "2027-06-30", "Safety", "active"),
        ("G-02", "ACC-PERS-01", "AI Workstation Rig", to_paise(120000), to_paise(78000), "2027-03-31", "Technology", "active"),
        ("G-03", "ACC-PERS-01", "Kyoto Vacation 2027", to_paise(150000), to_paise(42000), "2027-10-15", "Travel", "active"),
        ("G-04", "ACC-TEEN-01", "Gaming Console Fund", to_paise(25000), to_paise(18500), "2027-01-30", "Electronics", "active"),
        ("G-05", "ACC-BIZ-01", "Server Cluster Upgrade Reserve", to_paise(500000), to_paise(320000), "2027-08-31", "Capital", "active"),
    ]
    cursor.executemany(
        """INSERT INTO savings_goals (id, account_id, title, target_amount, current_amount, target_date, category, status)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
        savings_goals,
    )

    # 4. Transactions List
    txs = []
    t_id = 1

    # Personal Transactions
    personal_tx_data = [
        (-28000, "Rent Payment to Prestige Apartments", "Rent & Housing", "expense", "Prestige Estates", "NetBanking", 26),
        (115000, "Monthly Salary Credit - TechCorp", "Salary", "income", "TechCorp Global", "Bank Transfer", 25),
        (-3850, "Weekly Grocery Run - Nature's Basket", "Groceries", "expense", "Nature's Basket", "Card", 24),
        (-1420, "Dinner with Friends at Barbeque Nation", "Dining & Takeout", "expense", "Barbeque Nation", "UPI", 22),
        (-799, "Netflix Premium 4K Family Subscription", "Entertainment", "expense", "Netflix India", "Card", 20),
        (-799, "Netflix Premium 4K Family Subscription", "Entertainment", "expense", "Netflix India", "Card", 20),
        (-2400, "Electricity & Water Utility Bill", "Utilities & Bills", "expense", "State Electricity Board", "UPI", 18),
        (-1850, "Petrol Fuel Station Fill", "Transportation", "expense", "Indian Oil", "UPI", 16),
        (-4200, "Supermarket Stockup - BigBasket", "Groceries", "expense", "BigBasket", "UPI", 14),
        (18500, "Consulting Retainer Milestone", "Freelance", "income", "FinTech Advisors", "Bank Transfer", 12),
        (-3200, "Weekend Dining & Cocktails", "Dining & Takeout", "expense", "Social Kitchen", "Card", 10),
        (-1299, "Annual Gym Membership Installment", "Healthcare", "expense", "CultFit Gym", "UPI", 8),
        (-4500, "Winter Jacket & Apparel - Zara", "Shopping", "expense", "Zara Retail", "Card", 6),
        (-1100, "Uber Office Commute rides", "Transportation", "expense", "Uber Technologies", "UPI", 4),
        (-48000, "Suspicious Wire to CryptoX Exchange", "Investment & Trading", "expense", "CryptoX Global Ltd", "Bank Transfer", 2),
        (-850, "PharmEasy Prescription Medication", "Healthcare", "expense", "PharmEasy", "UPI", 1),
    ]

    for amt_inr, desc, cat, tx_type, cparty, method, days_ago in personal_tx_data:
        if "CryptoX" in desc:
            tx_dt = (now - timedelta(days=days_ago)).replace(hour=2, minute=45, second=0)
        else:
            tx_dt = now - timedelta(days=days_ago, hours=rng.randint(1, 12))
        tx_date = tx_dt.strftime("%Y-%m-%d %H:%M:%S")
        is_susp = 1 if "CryptoX" in desc else 0
        is_dup = 1 if "Netflix" in desc and t_id == 6 else 0
        txs.append((
            f"TX-PERS-{t_id:04d}",
            "ACC-PERS-01",
            tx_date,
            desc,
            to_paise(amt_inr),
            cat,
            tx_type,
            "completed",
            cparty,
            cparty,
            method,
            is_susp,
            is_dup,
            None,
            None,
            None,
            tx_date,
        ))
        t_id += 1

    # Teen Transactions
    teen_tx_data = [
        (5000, "Monthly Pocket Allowance from Dad", "Allowance", "income", "Rajesh Sharma", "UPI", 27, None),
        (-450, "Starbucks Cold Brew & Croissant", "Dining & Takeout", "expense", "Starbucks", "UPI", 21, None),
        (-1250, "Coding & Python Algorithms Course Book", "Education", "expense", "Crossword Books", "Card", 17, "APR-02"),
        (-320, "Cinema Ticket - IMAX Spider-Man", "Entertainment", "expense", "PVR Cinemas", "UPI", 12, None),
        (-850, "Steam Summer Game Purchase", "Entertainment", "expense", "Steam Games", "Card", 5, None),
        (-3500, "Razer Mechanical Gaming Headset", "Electronics", "expense", "Amazon Electronics", "Card", 1, "APR-01"),
    ]
    teen_linked_ids = {}
    for amt_inr, desc, cat, tx_type, cparty, method, days_ago, apr_id in teen_tx_data:
        tx_date = (now - timedelta(days=days_ago, hours=rng.randint(2, 8))).strftime("%Y-%m-%d %H:%M:%S")
        status = "pending_approval" if "Razer" in desc else "completed"
        tx_id = f"TX-TEEN-{t_id:04d}"
        if apr_id:
            teen_linked_ids[apr_id] = tx_id
        txs.append((
            tx_id,
            "ACC-TEEN-01",
            tx_date,
            desc,
            to_paise(amt_inr),
            cat,
            tx_type,
            status,
            cparty,
            cparty,
            method,
            0,
            0,
            apr_id,
            None,
            None,
            tx_date,
        ))
        t_id += 1

    # Parent Transactions
    parent_tx_data = [
        (185000, "Executive Salary Payout", "Salary", "income", "Enterprise Systems Corp", "Bank Transfer", 25),
        (-5000, "Allowance Transfer to Aarav", "Family Allowance", "expense", "Aarav Sharma", "UPI", 27),
        (-35000, "Home Mortgage EMI", "Housing", "expense", "HDFC Home Loan", "Bank Transfer", 24),
        (-12000, "Family Medical Insurance Premium", "Insurance", "expense", "Star Health", "NetBanking", 15),
        (-8400, "Monthly Household Groceries", "Groceries", "expense", "D-Mart", "Card", 10),
    ]
    for amt_inr, desc, cat, tx_type, cparty, method, days_ago in parent_tx_data:
        tx_date = (now - timedelta(days=days_ago)).strftime("%Y-%m-%d %H:%M:%S")
        txs.append((
            f"TX-PRNT-{t_id:04d}",
            "ACC-PARENT-01",
            tx_date,
            desc,
            to_paise(amt_inr),
            cat,
            tx_type,
            "completed",
            cparty,
            cparty,
            method,
            0,
            0,
            None,
            None,
            None,
            tx_date,
        ))
        t_id += 1

    # Business Transactions
    biz_tx_data = [
        (240000, "Client Milestone 2: Cloud Data Migration", "Client Revenue", "income", "Apex Retail Corp", "Bank Transfer", 28),
        (-45000, "AWS & GPU Compute Infrastructure", "Operations", "expense", "Amazon Web Services", "Card", 25),
        (180000, "Enterprise AI SaaS Annual License", "SaaS Revenue", "income", "Beacon Logistics", "Bank Transfer", 20),
        (-32000, "Office Co-Working Space Lease", "Facilities", "expense", "WeWork India", "NetBanking", 18),
        (-85000, "Hardware Components & IoT Sensors Batch #104", "Inventory", "expense", "Silico Components", "Bank Transfer", 14),
        (-65000, "Software Engineering Contractor Payroll", "Payroll", "expense", "DevSprint Agency", "Bank Transfer", 10),
        (95000, "API Integration Consulting Services", "Client Revenue", "income", "FinPulse Tech", "Bank Transfer", 7),
        (-14500, "Marketing & Google Ad Campaigns", "Marketing", "expense", "Google Ads", "Card", 3),
    ]
    for amt_inr, desc, cat, tx_type, cparty, method, days_ago in biz_tx_data:
        tx_date = (now - timedelta(days=days_ago)).strftime("%Y-%m-%d %H:%M:%S")
        txs.append((
            f"TX-BIZ-{t_id:04d}",
            "ACC-BIZ-01",
            tx_date,
            desc,
            to_paise(amt_inr),
            cat,
            tx_type,
            "completed",
            cparty,
            cparty,
            method,
            0,
            0,
            None,
            None,
            None,
            tx_date,
        ))
        t_id += 1

    # Reconcile seed opening balances so EVERY account has an opening-balance ledger row
    # and SUM(completed ledger rows) == accounts.balance (zero drift in ledger_check).
    completed_sums = {acc_id: 0 for acc_id in target_balances}
    for row in txs:
        if row[7] == "completed":
            completed_sums[row[1]] += row[4]

    open_date = (now - timedelta(days=35)).strftime("%Y-%m-%d %H:%M:%S")
    for idx, (acc_id, target_bal) in enumerate(target_balances.items(), start=1):
        diff = target_bal - completed_sums[acc_id]
        txs.append((
            f"TX-OPEN-{idx:04d}",
            acc_id,
            open_date,
            "Opening Balance Carryforward",
            diff,
            "Opening Balance",
            "opening",
            "completed",
            "FinSphere Ledger",
            "FinSphere Ledger",
            "Bank Transfer",
            0,
            0,
            None,
            None,
            None,
            open_date,
        ))

    cursor.executemany(
        """INSERT INTO transactions
           (id, account_id, date, description, amount, category, type, status,
            counterparty, merchant, payment_method, is_suspicious, is_duplicate,
            approval_id, idempotency_key, reversal_of, created_at)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        txs,
    )

    # 5. Family Approvals (with 48h expiry & limit reason)
    apr1_req = now - timedelta(days=1)
    apr2_req = now - timedelta(days=17)
    apr3_req = now - timedelta(days=35)
    approvals = [
        (
            "APR-01",
            "ACC-TEEN-01",
            "ACC-PARENT-01",
            to_paise(3500),
            "Razer Mechanical Gaming Headset",
            "Amazon Electronics",
            "Electronics",
            "pending",
            apr1_req.strftime("%Y-%m-%d %H:%M:%S"),
            (apr1_req + timedelta(hours=48)).strftime("%Y-%m-%d %H:%M:%S"),
            None,
            "",
            "Per-transaction limit (₹1,500); Daily limit (₹3,000); Category limit for Electronics (₹2,000)",
            teen_linked_ids.get("APR-01"),
        ),
        (
            "APR-02",
            "ACC-TEEN-01",
            "ACC-PARENT-01",
            to_paise(1250),
            "Coding & Python Algorithms Course Book",
            "Crossword Books",
            "Education",
            "approved",
            apr2_req.strftime("%Y-%m-%d %H:%M:%S"),
            (apr2_req + timedelta(hours=48)).strftime("%Y-%m-%d %H:%M:%S"),
            (now - timedelta(days=16)).strftime("%Y-%m-%d %H:%M:%S"),
            "Approved for academic study.",
            "",
            teen_linked_ids.get("APR-02"),
        ),
        (
            "APR-03",
            "ACC-TEEN-01",
            "ACC-PARENT-01",
            to_paise(4200),
            "In-Game Virtual Skins Bundle",
            "Steam Games",
            "Gaming",
            "rejected",
            apr3_req.strftime("%Y-%m-%d %H:%M:%S"),
            (apr3_req + timedelta(hours=48)).strftime("%Y-%m-%d %H:%M:%S"),
            (now - timedelta(days=34)).strftime("%Y-%m-%d %H:%M:%S"),
            "Too expensive for virtual gaming assets.",
            "Per-transaction limit (₹1,500)",
            None,
        ),
    ]
    cursor.executemany(
        """INSERT INTO family_approvals
           (id, teen_account_id, parent_account_id, amount, description, merchant, category, status,
            requested_at, expires_at, reviewed_at, parent_notes, limit_reason, linked_tx_id)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        approvals,
    )

    # 6. Business Invoices (Receivables & Payables)
    invoices = [
        ("INV-REC-101", "ACC-BIZ-01", "INV-2026-089", "Apex Retail Corp", to_paise(125000), (now + timedelta(days=12)).strftime("%Y-%m-%d"), (now - timedelta(days=18)).strftime("%Y-%m-%d"), "pending", "receivable", "Milestone 3 Deliverables - ERP Integration"),
        ("INV-REC-102", "ACC-BIZ-01", "INV-2026-090", "Zenith Bio Labs", to_paise(85000), (now - timedelta(days=5)).strftime("%Y-%m-%d"), (now - timedelta(days=35)).strftime("%Y-%m-%d"), "overdue", "receivable", "Data Analytics Pipeline Deployment"),
        ("INV-REC-103", "ACC-BIZ-01", "INV-2026-091", "Kaveri Logistics", to_paise(160000), (now + timedelta(days=25)).strftime("%Y-%m-%d"), (now - timedelta(days=5)).strftime("%Y-%m-%d"), "pending", "receivable", "Fleet Telemetry API Phase 1"),
        ("INV-PAY-201", "ACC-BIZ-01", "BILL-AWS-882", "Amazon Web Services", to_paise(48500), (now + timedelta(days=7)).strftime("%Y-%m-%d"), (now - timedelta(days=8)).strftime("%Y-%m-%d"), "pending", "payable", "Monthly Cloud Hosting & Elastic Cache"),
        ("INV-PAY-202", "ACC-BIZ-01", "BILL-HW-419", "Silico Components", to_paise(62000), (now + timedelta(days=15)).strftime("%Y-%m-%d"), (now - timedelta(days=10)).strftime("%Y-%m-%d"), "pending", "payable", "Next Batch Microcontroller Shipments"),
    ]
    cursor.executemany(
        """INSERT INTO business_invoices
           (id, account_id, invoice_number, client_name, amount, due_date, issue_date, status, type, description)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        invoices,
    )

    # 7. Business Inventory
    inventory = [
        ("INV-ITM-01", "ACC-BIZ-01", "Edge AI Gateway Node v2", "Hardware", 42, to_paise(6500), 15, (now - timedelta(days=14)).strftime("%Y-%m-%d")),
        ("INV-ITM-02", "ACC-BIZ-01", "RS485 Telemetry Modems", "Hardware", 12, to_paise(1850), 20, (now - timedelta(days=22)).strftime("%Y-%m-%d")),
        ("INV-ITM-03", "ACC-BIZ-01", "Industrial Environmental Sensors", "Sensors", 85, to_paise(920), 30, (now - timedelta(days=5)).strftime("%Y-%m-%d")),
        ("INV-ITM-04", "ACC-BIZ-01", "DIN-Rail Power Supplies 24V", "Electrical", 8, to_paise(2200), 15, (now - timedelta(days=30)).strftime("%Y-%m-%d")),
        ("INV-ITM-05", "ACC-BIZ-01", "IP67 Weatherproof Enclosures", "Accessories", 60, to_paise(1150), 25, (now - timedelta(days=12)).strftime("%Y-%m-%d")),
    ]
    cursor.executemany(
        """INSERT INTO business_inventory
           (id, account_id, item_name, category, quantity, unit_cost, reorder_level, last_restocked)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
        inventory,
    )

    # 8. AI Alerts
    alerts = [
        ("ALT-01", "ACC-PERS-01", "duplicate", "high", "Duplicate Charge Detected", "Two identical charges of ₹799.00 to 'Netflix Premium 4K' were processed on the same day.", "TX-PERS-0006", (now - timedelta(days=20)).strftime("%Y-%m-%d %H:%M:%S"), "active"),
        ("ALT-02", "ACC-PERS-01", "suspicious_activity", "critical", "Outlier Transaction Alert", "A transaction of ₹48,000.00 to 'CryptoX Global Ltd' occurred at 02:45 AM, exceeding 3.8x your average transaction amount.", "TX-PERS-0015", (now - timedelta(days=2)).strftime("%Y-%m-%d %H:%M:%S"), "active"),
        ("ALT-03", "ACC-PERS-01", "budget_overrun", "medium", "Budget Exceeded in Dining", "You have spent ₹10,450.00 on 'Dining & Takeout', which is 116% of your ₹9,000.00 monthly budget.", "B-PERS-03", (now - timedelta(days=3)).strftime("%Y-%m-%d %H:%M:%S"), "active"),
        ("ALT-04", "ACC-BIZ-01", "cash_flow_warning", "high", "Overdue Invoice Warning", "Invoice INV-2026-090 for Zenith Bio Labs (₹85,000.00) is 5 days overdue. Follow up recommended.", "INV-REC-102", (now - timedelta(days=1)).strftime("%Y-%m-%d %H:%M:%S"), "active"),
        ("ALT-05", "ACC-TEEN-01", "budget_overrun", "medium", "Approval Needed: Above Limit", "A transaction of ₹3,500.00 exceeds the ₹1,500.00 per-transaction limit and awaits parent review.", "APR-01", (now - timedelta(days=1)).strftime("%Y-%m-%d %H:%M:%S"), "active"),
    ]
    cursor.executemany(
        """INSERT INTO ai_alerts
           (id, account_id, alert_type, severity, title, message, related_id, created_at, status)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        alerts,
    )

    log_audit(
        conn,
        actor="system",
        action="seed_database",
        entity="database",
        entity_id="seed",
        details={"accounts": len(accounts), "transactions": len(txs), "profiles": len(profiles)},
    )
