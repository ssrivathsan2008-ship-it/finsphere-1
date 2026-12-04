# FinSphere — 3-Minute Demo Script

## Preparation

Reset the local database to a clean, reconciled seed state from PowerShell:

```powershell
python scripts/reset_demo.py
python -m streamlit run finsphere/app.py
```

Open `http://localhost:8501`. Default PINs: **Parent = `1234`**, **Teen = `0000`**.

---

## Demo Walkthrough (6 Steps)

### 1. Add a Transaction (Auto-Categorized) — *0:30*
- Navigate to **Personal** → **Ledger**.
- Enter Description `Swiggy Lunch Bowl`, Merchant `Swiggy`, Amount `320`, Type `expense`, Category `Auto-Detect`.
- Note the live AI suggestion (`Dining & Takeout`), then click **Record Transaction**.
- Point out the toast confirmation and the new ledger row. (Optionally click **Correct** on any row to teach `learned_rules`.)

### 2. Duplicate Flagged — *0:30*
- Immediately submit the same `Swiggy Lunch Bowl` (`320` INR) expense again.
- Show that the transaction is saved with status **`flagged`** (not deducted from balance) and appears in **Flagged Duplicates** (and on the Dashboard **Attention** feed).
- Click **Confirm Duplicate (Reverse)** to post an offsetting reversal row while keeping the ledger balanced.

### 3. Teen Over-Limit Approval — *0:45*
- In the sidebar under **Profile Access**, select **Parent · Rajesh**, enter PIN `1234`, and click **Unlock Profile**.
- Navigate to **Family** → **Limits & Pay** and click **Disburse Monthly Allowance** (showing `last_disbursed_month` disables double payout in the same month).
- Go to **Simulator** and submit `Mechanical Gaming Keyboard` at `Amazon India` for `2400` INR (above the `₹1,500` per-transaction limit).
- Open **Approvals**, inspect the exceeded-limit badge, teen month-to-date progress bar, and 48h expiry countdown, then click **Approve** and confirm in the dialog.

### 4. Business Shortfall Banner — *0:35*
- Navigate to **Business** → **Invoices** and issue a near-term `payable` bill (e.g., `BILL-DEMO-999`, `Cloud GPU Cluster`, `500000` INR, due in 3 days).
- Switch to **Forecast**: highlight the amber shortfall vertical line on the 30-day chart and the warning banner (`"Cash dips below ₹0 on <date> unless <invoice> is collected"`).
- Click **Send reminder** to queue the collection follow-up.

### 5. Injected Payment Failure Recovers — *0:30*
- Navigate to **Reliability**.
- Click **Simulate Timeout** (or **Simulate Crash Mid-Write**): show the `failed` state on the payment timeline (`initiated -> failed`) while the **Ledger verified: 0 mismatches** badge stays green.
- Click **Retry Failed Payments**: the payment transitions through retry to `completed` and every attempt appears in the **Retry & Reliability Audit Log**.
- Click **Simulate Duplicate Webhook** to show two identical webhook deliveries producing a single ledger transaction.

### 6. Ledger Verified — *0:10*
- Confirm the top banner reads **`Ledger verified: 0 mismatches`** across all 4 accounts (`reconcile()`).
