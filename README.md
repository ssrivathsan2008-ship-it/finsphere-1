# FinSphere

Unified Personal, Family, and Small-Business Finance Platform built with Python, Streamlit, SQLite, Plotly, and pandas.

---

## Architecture

```text
finsphere-main/
├── .streamlit/
│   ├── config.toml                # Dark theme & server settings
│   └── secrets.toml.example       # Database URL, HTTPS Supabase sync & disabled SMTP template
├── docs/DEMO.md                   # 3-minute end-to-end demo script
├── scripts/reset_demo.py          # Scripted demo database reset & reconcile check
├── supabase/migrations/
│   ├── 20261204000001_init_finsphere.sql                 # Initial Postgres schema
│   ├── 20261205000001_stage1_schema_and_immutability.sql # 21 tables, triggers & ledger_check view
│   └── 20261205000002_stage2_seed_demo_users.sql         # Seeded demo users & FLINK-01 link
├── tests/                         # Pytest suite (isolated SQLite DBs; Postgres schema when configured)
└── finsphere/
    ├── app.py                     # Streamlit shell, login/logout, role navigation, startup recovery
    ├── money.py                   # Integer paise conversions (to_paise, from_paise, fmt_inr)
    ├── exceptions.py              # InsufficientFunds, InvalidApprovalState, InvalidStateTransition, Auth errors
    ├── database/
    │   ├── db.py                  # Schema v7, Postgres psycopg pool + SQLite BEGIN IMMEDIATE fallback
    │   ├── seed_data.py           # Initial personal, family, teen, business & demo user seed data (paise)
    │   └── supabase_sync.py       # Optional HTTPS Port 443 Data API sync across all 21 tables
    ├── models/entities.py         # Dataclass domain entities
    ├── modules/
    │   ├── ai_engine.py           # Categorizer (learned_rules + 5+ char fallback), LOO Z-score,
    │   │                          # zero-filled seasonal forecast, budget pace & detect_shortfall()
    │   ├── auth.py                # bcrypt password login, 10-min lockout, Actor, role/account/PIN guards
    │   ├── business.py            # Sales, inventory, auto-overdue invoices, cash-flow metrics
    │   ├── family.py              # 4-tier teen limits, 48h approval expiry, monthly allowance guard
    │   ├── feed_ingestion.py      # FeedAdapter, HMAC-SHA256 SimulatedUPIProvider, feed_events dedupe
    │   ├── notifications.py       # Idempotent daily checks, notifications feed, Draft reminder, opt-in SMTP
    │   ├── personal.py            # Personal transactions, reversals, query-computed budgets, goals
    │   ├── pipeline.py            # Pre/post write duplicate, anomaly, & query-budget pipeline
    │   ├── reliability.py         # Payment state machine, fault simulator, retries, reconcile()
    │   ├── transaction_tracker.py # Manual CSV import, batch/row dedupe, unified history & AI insights
    │   └── upi.py                 # NPCI UPI intent URI & QR code initiation (PENDING state, no PINs)
    └── ui/
        ├── theme.py               # Central design tokens & all CSS (zero inline styles elsewhere)
        ├── charts.py              # Shared dark Plotly charts (sparkline, area, donut, forecast, monthly bar)
        ├── components.py          # Cards, pills, thin progress bars, SVG goal rings, skeletons
        ├── overview_view.py       # Role-scoped Command Dashboard & one-tap Attention feed
        ├── notifications_view.py  # Notification inbox, filter, mark-all-read
        ├── personal_view.py       # Ledger, budgets, goal rings, category correction dialog
        ├── upi_transactions_view.py # UPI payment links/QR, confirmed CSV import, transaction history & AI
        ├── family_view.py         # Role-scoped parent approvals (with PIN dialog), limit meters, teen view
        ├── business_view.py       # Forecast + shortfall banner, invoice aging, Draft reminder, inventory
        └── reliability_view.py    # State timeline, simulator, SIMULATED UPI feed, retry log, reconcile badge
```

### Core Data & Intelligence Capabilities
- **Integer Paise Accounting**: All monetary values are stored and calculated as `INTEGER` paise (`1 INR = 100 paise`) and formatted only at the UI edge via `finsphere.money.fmt_inr()`.
- **Categorizer & Learned Rules**: Whole-token-first matching with substring fallback restricted to keywords of 5+ characters, checked after user-trained overrides in `learned_rules`.
- **Unified Transaction Pipeline**: Every transaction write across personal, family, and business accounts executes duplicate detection (saving flagged duplicates as `status = 'flagged'` pending Confirm or Dismiss), leave-one-out Z-score + nocturnal/high-risk anomaly checks, and query-computed budget checks (`80%` / `100%`) with deduplicated `ai_alerts`.
- **Family Governance**: Four-tier teen limits (per-transaction, daily, monthly, and per-category caps), 48-hour approval expiration (`expire_stale_approvals()`), `last_disbursed_month` allowance double-pay guard, and service-layer PIN/role enforcement.
- **Business Forecasting & Shortfall Detection**: Zero-fills missing historical days, models weekly day-of-week seasonality, incorporates unpaid receivables/payables by `due_date`, auto-marks overdue invoices on read, and identifies the first `lower_bound < 0` date with `detect_shortfall()`.

---

## How We Handle Failures

1. **Atomic Transactions (`db.transaction()`) & Locking**: Multi-step writes run inside `SERIALIZABLE` transactions with `lock_accounts()` (`SELECT ... FOR UPDATE ORDER BY id ASC`) on PostgreSQL/Supabase, or `BEGIN IMMEDIATE` on local SQLite fallback, rolling back completely on any mid-write failure.
2. **Overdraft Protection**: Every debit path (personal expense, savings contribution, payable invoice settlement, inventory restock, allowance disbursal, teen spend, and approval-time re-check) validates sufficient balance inside the transaction and raises `InsufficientFunds` before mutating balances.
3. **Idempotency Keys**: Write operations accept an optional `idempotency_key` recorded on `transactions` (`UNIQUE`) and `idempotency_keys`. Replaying the same key returns the original result and creates zero additional ledger rows or balance changes.
4. **Immutable Ledger & Append-Only Audit Log**: Completed ledger rows are never deleted or modified on amount/account (`trg_tx_no_delete`, `trg_tx_immutable_amount_account`); corrections and duplicate confirmations post offsetting `reversal` rows (`reversal_of`). Every write appends an entry to `audit_log` inside the same transaction, enforced by `BEFORE UPDATE` and `BEFORE DELETE` triggers on both Postgres and SQLite.
5. **Payment State Machine & Webhook Feed Integrity**: Gateway payments follow `initiated -> pending -> completed | failed -> reversed`, raising `InvalidStateTransition` on illegal jumps and updating balances only upon `completed`. Failed payments are retried via `retry_failed()` with exponential backoff, a `max_attempts` cap, and per-attempt `payment_attempts` audit logging. Incoming feed events verify HMAC-SHA256 signatures and deduplicate `(provider, event_id)` in `feed_events`.
6. **Reconciliation & Startup Recovery**: On startup, `recover_incomplete_operations()` safely moves stale incomplete operations to `failed`. `reconcile()` verifies `account.balance == SUM(completed transactions)` for every account and checks for stuck pending transactions, backed by the SQL `ledger_check` (`security_invoker = true`) view on Postgres.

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

1. **Direct Supabase Postgres (`DATABASE_URL` / `[database].url`)** — uses `psycopg` + `psycopg_pool` connection pooling (`prepare_threshold=None` for PgBouncer transaction pooling, `SERIALIZABLE` transactions, `SELECT ... FOR UPDATE`). Ideal when outbound TCP ports `5432`/`6543` are reachable.
2. **HTTPS Port 443 Data API (`SUPABASE_URL` + `SUPABASE_KEY`)** — mirrors writes across all 21 tables to Supabase over HTTPS port `443` when direct Postgres TCP ports `5432`/`6543` are blocked by a local firewall (reads continue from local SQLite fallback when Postgres TCP is unreachable).

### Setup
1. Apply the migrations in order in your Supabase **SQL Editor** (or Supabase MCP):
   - [supabase/migrations/20261204000001_init_finsphere.sql](supabase/migrations/20261204000001_init_finsphere.sql)
   - [supabase/migrations/20261205000001_stage1_schema_and_immutability.sql](supabase/migrations/20261205000001_stage1_schema_and_immutability.sql) (all 21 RLS-locked tables, immutability triggers, `ledger_check` `security_invoker` view)
   - [supabase/migrations/20261205000002_stage2_seed_demo_users.sql](supabase/migrations/20261205000002_stage2_seed_demo_users.sql) (demo `users` + `family_links`)
2. Copy `.streamlit/secrets.toml.example` to `.streamlit/secrets.toml` (git-ignored) and set either `DATABASE_URL` / `[database].url` (for direct Postgres) or `SUPABASE_URL` + `SUPABASE_KEY` (server-side secret / `service_role` key for HTTPS 443 sync).
3. Run `python scripts/reset_demo.py` and `python -m streamlit run finsphere/app.py`.

---

## Proactive Notifications & Optional Email

- **In-App Daily Checks (`run_daily_checks()`)**: Runs idempotently once per account/category/day on app load and logs deduplicated notifications for business cash shortfalls, overdue receivables, budget-pace predictions (`"At this pace <Category> runs out on <date>"`), and parent alerts when teen spend crosses `80%` of monthly limit.
- **Draft Reminder**: Clicking **Draft reminder** on an overdue invoice in **Business → Invoices** renders a copyable polite reminder message (`st.code`) instead of sending unverified external messages.
- **Email / SMS**: No SMS provider is integrated. Optional SMTP email delivery is **disabled by default** (`[smtp].enabled = false` in `.streamlit/secrets.toml`).

---

## Demo Accounts (Demo-Only)

Seeded accounts use `bcrypt` password hashes (10-minute lockout after 5 failed attempts). **For demo/testing only — do not use these passwords in production:**

| Role | Username | Email | Password (Demo-Only) | Accessible Accounts |
| :--- | :--- | :--- | :--- | :--- |
| **individual** | `alex` | `alex@finsphere.demo` | `DemoInd!2026` | `ACC-PERS-01` |
| **parent** | `rajesh` | `rajesh@finsphere.demo` | `DemoParent!2026` | `ACC-PARENT-01` + linked `ACC-TEEN-01` (`family_links`) |
| **teen** | `aarav` | `aarav@finsphere.demo` | `DemoTeen!2026` | `ACC-TEEN-01` (no approval queue or limit controls) |
| **business_owner** | `nexar` | `nexar@finsphere.demo` | `DemoBiz!2026` | `ACC-BIZ-01` |

Parent approval PIN (salted PBKDF2-HMAC-SHA256, demo-only): **`1234`**.

---

## Running Tests

By default, pytest runs against isolated temporary SQLite databases (and never modifies `finsphere/data/finsphere.db`). When `TEST_DATABASE_URL` or `DATABASE_URL` is configured and reachable, `tests/conftest.py` runs each test inside a fresh throwaway PostgreSQL schema and drops it on teardown:

```powershell
python -m pytest -v
```

---

## UPI Payments, CSV Import & Simulated Feed (What Is Simulated)

- **NPCI UPI Intent & QR (`upi://pay?...`)**: Enter recipient VPA, name, INR amount, note, and preferred app (`Google Pay`, `PhonePe`, `Paytm`, `BHIM`, or generic UPI intent) to generate a dynamic UPI URI, scannable PNG QR code, and device app launch button. Initiated intents stay **`PENDING`** and never alter account balances.
- **SIMULATED UPI Feed (`SimulatedUPIProvider`)**: The **"Simulate Incoming UPI Payments (SIMULATED)"** panel in **Reliability Center** uses `SimulatedUPIProvider` to emit locally signed HMAC-SHA256 webhook events (success, failure, duplicate delivery, and out-of-order delivery) into `feed_events`. There is **no real bank connection** or live PSP webhook receiver here: a real payment provider webhook requires a small **separate HTTPS HTTP service** because Streamlit cannot accept inbound POST webhook requests.
- **Manual Bank CSV Import**: Supports uploading downloaded bank/UPI CSV exports with auto-detected & customizable column mapping, dry-run counts (`new` / `duplicate` / `invalid`), explicit confirmation checkbox, SHA-256 batch duplicate blocking (`csv_import_batches`), per-row `external_id` deduplication, and full `ai_engine.py` + `pipeline.py` processing (no live Google Pay API access is claimed).
