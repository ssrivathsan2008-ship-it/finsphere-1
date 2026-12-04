# FinSphere

Unified Personal, Family, and Small-Business Finance Platform built with Python, Streamlit, SQLite, Plotly, and pandas.

---

## Architecture

```text
finsphere-main/
├── .streamlit/config.toml         # Dark theme & server settings
├── docs/DEMO.md                   # 3-minute end-to-end demo script
├── scripts/reset_demo.py          # Scripted demo database reset & reconcile check
├── tests/                         # Pytest suite using isolated temporary SQLite DBs
└── finsphere/
    ├── app.py                     # Streamlit shell, navigation, startup recovery, PIN switcher
    ├── money.py                   # Integer paise conversions (to_paise, from_paise, fmt_inr)
    ├── exceptions.py              # InsufficientFunds, InvalidApprovalState, InvalidStateTransition
    ├── database/
    │   ├── db.py                  # BEGIN IMMEDIATE transactions, schema v5, idempotency, audit_log
    │   └── seed_data.py           # Initial personal, family, teen, and business seed data (paise)
    ├── models/entities.py         # Dataclass domain entities
    ├── modules/
    │   ├── ai_engine.py           # Categorizer (learned_rules + 5+ char fallback), LOO Z-score,
    │   │                          # zero-filled seasonal forecast, detect_shortfall()
    │   ├── auth.py                # Salted PBKDF2 4-digit PIN auth & Parent/Teen role guards
    │   ├── pipeline.py            # Pre/post write duplicate, anomaly, & query-budget pipeline
    │   ├── personal.py            # Personal transactions, reversals, query-computed budgets, goals
    │   ├── family.py              # 4-tier teen limits, 48h approval expiry, monthly allowance guard
    │   ├── business.py            # Sales, inventory, auto-overdue invoices, cash-flow metrics
    │   └── reliability.py         # Payment state machine, fault simulator, retries, reconcile()
    └── ui/
        ├── theme.py               # Central design tokens & all CSS (zero inline styles elsewhere)
        ├── charts.py              # Shared dark Plotly charts (sparkline, area, donut, forecast)
        ├── components.py          # Cards, pills, thin progress bars, SVG goal rings, skeletons
        ├── overview_view.py       # Command Dashboard & one-tap Attention feed
        ├── personal_view.py       # Ledger, budgets, goal rings, category correction dialog
        ├── family_view.py         # Approval cards, limit meters, allowance schedule, simulator
        ├── business_view.py       # Forecast + shortfall banner, invoice aging, inventory, sales
        └── reliability_view.py    # State timeline, failure simulator, retry log, reconcile badge
```

### Core Data & Intelligence Capabilities
- **Integer Paise Accounting**: All monetary values are stored and calculated as `INTEGER` paise (`1 INR = 100 paise`) and formatted only at the UI edge via `finsphere.money.fmt_inr()`.
- **Categorizer & Learned Rules**: Whole-token-first matching with substring fallback restricted to keywords of 5+ characters, checked after user-trained overrides in `learned_rules`.
- **Unified Transaction Pipeline**: Every transaction write across personal, family, and business accounts executes duplicate detection (saving flagged duplicates as `status = 'flagged'` pending Confirm or Dismiss), leave-one-out Z-score + nocturnal/high-risk anomaly checks, and query-computed budget checks (`80%` / `100%`) with deduplicated `ai_alerts`.
- **Family Governance**: Four-tier teen limits (per-transaction, daily, monthly, and per-category caps), 48-hour approval expiration (`expire_stale_approvals()`), `last_disbursed_month` allowance double-pay guard, and service-layer PIN/role enforcement.
- **Business Forecasting & Shortfall Detection**: Zero-fills missing historical days, models weekly day-of-week seasonality, incorporates unpaid receivables/payables by `due_date`, auto-marks overdue invoices on read, and identifies the first `lower_bound < 0` date with `detect_shortfall()`.

---

## How We Handle Failures

1. **Atomic Transactions (`db.transaction()`)**: Every multi-step write runs on a single SQLite connection inside `BEGIN IMMEDIATE` and rolls back completely if any exception occurs mid-operation.
2. **Overdraft Protection**: Every debit path (personal expense, savings contribution, payable invoice settlement, inventory restock, allowance disbursal, teen spend, and approval-time re-check) validates sufficient balance inside the transaction and raises `InsufficientFunds` before mutating balances.
3. **Idempotency Keys**: Write operations accept an optional `idempotency_key` recorded on `transactions` (`UNIQUE`) and `idempotency_keys`. Replaying the same key returns the original result and creates zero additional ledger rows or balance changes.
4. **Immutable Ledger & Append-Only Audit Log**: Completed ledger rows are never edited or deleted; corrections and duplicate confirmations post offsetting `reversal` rows (`reversal_of`). Every write appends an entry to `audit_log` inside the same transaction, protected by SQLite `BEFORE UPDATE` and `BEFORE DELETE` triggers.
5. **Payment State Machine & Retries**: Gateway payments follow `initiated -> pending -> completed | failed -> reversed`, raising `InvalidStateTransition` on illegal jumps and updating balances only upon `completed`. Failed payments are retried via `retry_failed()` with exponential backoff, a `max_attempts` cap, and per-attempt audit logging.
6. **Reconciliation & Startup Recovery**: On startup, `recover_incomplete_operations()` safely moves stale incomplete operations to `failed`. `reconcile()` verifies `account.balance == SUM(completed transactions)` for every account and checks for stuck pending transactions, raising critical `ai_alerts` on any discrepancy.

---

## Running on Windows PowerShell

Install dependencies (pinned versions):

```powershell
python -m pip install -r requirements.txt
```

Optional — reset/seed the local SQLite database explicitly (the app also auto-generates `finsphere/data/finsphere.db` from seed data on first run):

```powershell
python scripts/reset_demo.py
```

Start the Streamlit application:

```powershell
python -m streamlit run finsphere/app.py
```

Or use the included launcher:

```powershell
python run_finsphere.py
```

---

## Connecting to Supabase

FinSphere supports two Supabase integration paths:

1. **Direct Supabase Postgres (`DATABASE_URL`)** — uses `psycopg` connection pooling (`prepare_threshold=None` for PgBouncer transaction pooling, `SERIALIZABLE` transactions). Ideal on Streamlit Cloud or any network allowing outbound TCP ports `5432`/`6543`.
2. **HTTPS Port 443 Data API (`SUPABASE_URL` + `SUPABASE_KEY`)** — syncs all 14 tables to Supabase over HTTPS port `443` when outbound Postgres TCP ports `5432`/`6543` are blocked by a local firewall.

### Setup
1. Apply [supabase/migrations/20261204000001_init_finsphere.sql](supabase/migrations/20261204000001_init_finsphere.sql) in your Supabase **SQL Editor** (creates all 14 tables with `BIGINT` paise columns, indexed foreign keys, append-only `audit_log` triggers, and Row Level Security enabled with `anon`/`authenticated` Data API table access revoked).
2. Copy `.streamlit/secrets.toml.example` to `.streamlit/secrets.toml` (git-ignored) and set either `DATABASE_URL` (for direct Postgres) or `SUPABASE_URL` + `SUPABASE_KEY` (server-side `service_role` / secret key for HTTPS 443 sync).
3. Run `python scripts/reset_demo.py` and `python -m streamlit run finsphere/app.py`.

---

## Default Profile PINs

Switch profiles in the sidebar under **Profile Access** and unlock with the 4-digit PIN (stored as salted PBKDF2-HMAC-SHA256 hashes):

| Profile | Account | Default PIN | Capabilities |
| :--- | :--- | :--- | :--- |
| **Parent** (`Rajesh Sharma`) | `ACC-PARENT-01` | `1234` | View approval queue, approve/reject requests, disburse allowance, update teen limits |
| **Teen** (`Aarav Sharma`) | `ACC-TEEN-01` | `0000` | View teen balance/limit meters and submit teen spends (no approval queue access) |

---

## Running Tests

All tests run against isolated temporary SQLite databases via `pytest` fixtures and never touch `finsphere/data/finsphere.db`:

```powershell
python -m pytest
```
