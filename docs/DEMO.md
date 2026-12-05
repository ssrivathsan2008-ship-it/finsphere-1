# FinSphere — 3-Minute Demo Script

## Preparation

Reset the database to a clean, reconciled seed state from PowerShell:

```powershell
python scripts/reset_demo.py
python -m streamlit run finsphere/app.py
```

Open `http://localhost:8501`. Sign in using the **Demo Accounts (Demo-Only)** credentials listed in `README.md` (`alex` for Personal, `rajesh` for Parent / `aarav` for Teen, `nexar` for Business Owner). Parent 4-digit approval PIN (demo-only): **`1234`**.

---

## Demo Walkthrough (6 Steps)

### 1. Sign In, Add a Transaction & Flagged Duplicate — *0:35*
- Sign in as `alex` (`individual`). Navigate to **Personal** → **Ledger**.
- Enter Description `Swiggy Lunch Bowl`, Merchant `Swiggy`, Amount `320`, Type `expense`, Category `Auto-Detect`.
- Note the live AI suggestion (`Dining & Takeout`), then click **Record Transaction**.
- Immediately submit the exact same `Swiggy Lunch Bowl` (`320` INR) expense again.
- Show that the repeat is saved with status **`flagged`** (not deducted from balance) and appears in **Flagged Duplicates** (and the **Overview** Attention feed).
- Click **Confirm Duplicate (Reverse)** to post an offsetting reversal row while keeping the ledger balanced.

### 2. UPI Intent / QR & Confirmed CSV Import — *0:30*
- Navigate to **UPI & Transactions**.
- Generate a dynamic NPCI `upi://pay?...` link and QR code (`PENDING` only — balances stay untouched).
- In **Bank / UPI CSV Import**, preview the dry-run counts (`new` / `duplicate` / `invalid`), tick the confirmation checkbox, and click **Confirm & Import Valid Rows into FinSphere Ledger**.

### 3. Role-Scoped Teen & Parent Approval with 4-Digit PIN — *0:45*
- Click **Log Out** in the sidebar and sign in as `aarav` (`teen`): confirm the Teen view hides the Parent Approval queue and limit controls.
- Open **Family** → **Teen Purchase Simulator** and submit `Mechanical Gaming Keyboard` at `Amazon India` for `2400` INR (above the `₹1,500` per-transaction limit) to queue a `pending` approval.
- **Log Out**, sign in as `rajesh` (`parent`), open **Family** → **Approvals**, click **Approve**, enter Parent PIN **`1234`** inside the **Confirm Parent Decision** dialog, and confirm.
- Optionally open **Limits & Pay** and click **Disburse Monthly Allowance** (showing `last_disbursed_month` blocks duplicate payout in the same month).

### 4. Business Shortfall, Notifications & Draft Reminder — *0:35*
- **Log Out** and sign in as `nexar` (`business_owner`).
- Navigate to **Business** → **Invoices** and issue a near-term `payable` bill (e.g., `BILL-DEMO-999`, `Cloud GPU Cluster`, `500000` INR, due in 3 days).
- Switch to **Forecast**: highlight the amber shortfall marker and warning banner.
- Open **Notifications** (notice the unread badge `(N)` in the sidebar) to view shortfall, budget-pace run-out predictions, and overdue invoice alerts; click **Draft reminder** on an overdue receivable in **Invoices** to copy the polite reminder text.

### 5. Payment Failures & Simulated UPI Webhook Feed — *0:25*
- Navigate to **Reliability**.
- Click **Simulate Timeout** (or **Simulate Crash Mid-Write**): show the `failed` state on the payment timeline (`initiated -> failed`) while **Ledger Check** remains `0 mismatches`.
- Click **Retry Failed Payments**: the payment recovers to `completed` and every attempt is logged in **Retry & Reliability Audit Log**.
- Open **Simulate Incoming UPI Payments (SIMULATED)** and trigger `success`, `failure`, `duplicate_delivery`, and `out_of_order` events to demonstrate HMAC-SHA256 verification and `(provider, event_id)` deduplication.

### 6. Ledger Verified — *0:10*
- Confirm the sidebar **Ledger Check** indicator reads **`0 mismatches`** across all accounts (`reconcile()`).
