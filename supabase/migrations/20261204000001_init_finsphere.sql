-- FinSphere Supabase Postgres Migration
-- Stores all monetary values as BIGINT paise (1 INR = 100 paise).
-- Enables Row Level Security on every public table and enforces append-only audit_log.

CREATE TABLE IF NOT EXISTS public.accounts (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    account_type TEXT NOT NULL, -- 'personal', 'family_parent', 'family_teen', 'business'
    balance BIGINT NOT NULL DEFAULT 0,
    currency TEXT NOT NULL DEFAULT 'INR',
    monthly_allowance BIGINT NOT NULL DEFAULT 0,
    spending_limit BIGINT NOT NULL DEFAULT 0,
    daily_limit BIGINT NOT NULL DEFAULT 0,
    monthly_limit BIGINT NOT NULL DEFAULT 0,
    last_disbursed_month TEXT DEFAULT NULL,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS public.transactions (
    id TEXT PRIMARY KEY,
    account_id TEXT NOT NULL REFERENCES public.accounts(id) ON DELETE CASCADE,
    date TEXT NOT NULL,
    description TEXT NOT NULL,
    amount BIGINT NOT NULL, -- Paise: positive = credit, negative = debit
    category TEXT NOT NULL,
    type TEXT NOT NULL, -- 'income', 'expense', 'transfer', 'opening', 'reversal'
    status TEXT NOT NULL DEFAULT 'completed', -- 'completed', 'pending_approval', 'rejected', 'flagged', 'initiated', 'pending', 'failed', 'reversed'
    counterparty TEXT DEFAULT '',
    merchant TEXT DEFAULT '',
    payment_method TEXT DEFAULT 'UPI',
    is_suspicious INTEGER DEFAULT 0,
    is_duplicate INTEGER DEFAULT 0,
    approval_id TEXT DEFAULT NULL,
    payment_id TEXT DEFAULT NULL,
    idempotency_key TEXT UNIQUE DEFAULT NULL,
    reversal_of TEXT DEFAULT NULL,
    source TEXT NOT NULL DEFAULT 'manual',
    external_id TEXT DEFAULT NULL,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS public.budgets (
    id TEXT PRIMARY KEY,
    account_id TEXT NOT NULL REFERENCES public.accounts(id) ON DELETE CASCADE,
    category TEXT NOT NULL,
    month_year TEXT NOT NULL, -- 'YYYY-MM'
    allocated_amount BIGINT NOT NULL,
    spent_amount BIGINT NOT NULL DEFAULT 0,
    UNIQUE (account_id, category, month_year)
);

CREATE TABLE IF NOT EXISTS public.savings_goals (
    id TEXT PRIMARY KEY,
    account_id TEXT NOT NULL REFERENCES public.accounts(id) ON DELETE CASCADE,
    title TEXT NOT NULL,
    target_amount BIGINT NOT NULL,
    current_amount BIGINT NOT NULL DEFAULT 0,
    target_date TEXT NOT NULL,
    category TEXT DEFAULT 'General',
    status TEXT DEFAULT 'active'
);

CREATE TABLE IF NOT EXISTS public.family_approvals (
    id TEXT PRIMARY KEY,
    teen_account_id TEXT NOT NULL REFERENCES public.accounts(id) ON DELETE CASCADE,
    parent_account_id TEXT NOT NULL REFERENCES public.accounts(id) ON DELETE CASCADE,
    amount BIGINT NOT NULL,
    description TEXT NOT NULL,
    merchant TEXT DEFAULT '',
    category TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'pending', -- 'pending', 'approved', 'rejected', 'expired'
    requested_at TEXT NOT NULL,
    expires_at TEXT DEFAULT NULL,
    reviewed_at TEXT,
    parent_notes TEXT DEFAULT '',
    limit_reason TEXT DEFAULT '',
    linked_tx_id TEXT DEFAULT NULL
);

CREATE TABLE IF NOT EXISTS public.category_limits (
    id TEXT PRIMARY KEY,
    account_id TEXT NOT NULL REFERENCES public.accounts(id) ON DELETE CASCADE,
    category TEXT NOT NULL,
    monthly_cap BIGINT NOT NULL,
    updated_at TEXT NOT NULL,
    UNIQUE (account_id, category)
);

CREATE TABLE IF NOT EXISTS public.profiles (
    id TEXT PRIMARY KEY,
    account_id TEXT NOT NULL REFERENCES public.accounts(id) ON DELETE CASCADE,
    role TEXT NOT NULL UNIQUE, -- 'parent', 'teen'
    display_name TEXT NOT NULL,
    pin_hash TEXT NOT NULL,
    pin_salt TEXT NOT NULL,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS public.business_invoices (
    id TEXT PRIMARY KEY,
    account_id TEXT NOT NULL REFERENCES public.accounts(id) ON DELETE CASCADE,
    invoice_number TEXT NOT NULL,
    client_name TEXT NOT NULL,
    amount BIGINT NOT NULL,
    due_date TEXT NOT NULL,
    issue_date TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'pending', -- 'paid', 'pending', 'overdue'
    type TEXT NOT NULL DEFAULT 'receivable', -- 'receivable', 'payable'
    description TEXT DEFAULT ''
);

CREATE TABLE IF NOT EXISTS public.business_inventory (
    id TEXT PRIMARY KEY,
    account_id TEXT NOT NULL REFERENCES public.accounts(id) ON DELETE CASCADE,
    item_name TEXT NOT NULL,
    category TEXT NOT NULL,
    quantity INTEGER NOT NULL DEFAULT 0,
    unit_cost BIGINT NOT NULL DEFAULT 0,
    reorder_level INTEGER NOT NULL DEFAULT 10,
    last_restocked TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS public.ai_alerts (
    id TEXT PRIMARY KEY,
    account_id TEXT NOT NULL REFERENCES public.accounts(id) ON DELETE CASCADE,
    alert_type TEXT NOT NULL,
    severity TEXT NOT NULL DEFAULT 'medium',
    title TEXT NOT NULL,
    message TEXT NOT NULL,
    related_id TEXT DEFAULT '',
    created_at TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'active'
);

CREATE TABLE IF NOT EXISTS public.audit_log (
    id TEXT PRIMARY KEY,
    ts TEXT NOT NULL,
    actor TEXT NOT NULL,
    action TEXT NOT NULL,
    entity TEXT NOT NULL,
    entity_id TEXT NOT NULL,
    details_json TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS public.idempotency_keys (
    key TEXT PRIMARY KEY,
    operation TEXT NOT NULL,
    result_json TEXT NOT NULL,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS public.learned_rules (
    id TEXT PRIMARY KEY,
    pattern TEXT NOT NULL UNIQUE,
    category TEXT NOT NULL,
    match_type TEXT NOT NULL DEFAULT 'keyword',
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS public.payments (
    id TEXT PRIMARY KEY,
    account_id TEXT NOT NULL REFERENCES public.accounts(id) ON DELETE CASCADE,
    tx_id TEXT UNIQUE DEFAULT NULL,
    amount BIGINT NOT NULL,
    description TEXT NOT NULL,
    category TEXT NOT NULL DEFAULT 'Operations',
    merchant TEXT DEFAULT '',
    payment_method TEXT DEFAULT 'UPI',
    status TEXT NOT NULL DEFAULT 'initiated', -- 'initiated', 'pending', 'completed', 'failed', 'reversed'
    failure_mode TEXT DEFAULT NULL,
    error_message TEXT DEFAULT '',
    attempt_count INTEGER NOT NULL DEFAULT 0,
    max_attempts INTEGER NOT NULL DEFAULT 3,
    next_retry_at TEXT DEFAULT NULL,
    idempotency_key TEXT UNIQUE DEFAULT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS public.upi_payments (
    id TEXT PRIMARY KEY,
    account_id TEXT NOT NULL REFERENCES public.accounts(id) ON DELETE CASCADE,
    reference_id TEXT NOT NULL UNIQUE,
    recipient_name TEXT NOT NULL,
    recipient_upi_id TEXT NOT NULL,
    amount BIGINT NOT NULL,
    currency TEXT NOT NULL DEFAULT 'INR',
    description TEXT NOT NULL,
    preferred_app TEXT DEFAULT 'Default UPI Intent (Any App)',
    upi_uri TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'PENDING',
    psp_provider TEXT DEFAULT 'Unverified Intent (No PSP)',
    idempotency_key TEXT UNIQUE DEFAULT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS public.csv_import_batches (
    id TEXT PRIMARY KEY,
    account_id TEXT NOT NULL REFERENCES public.accounts(id) ON DELETE CASCADE,
    filename TEXT NOT NULL,
    file_hash TEXT NOT NULL,
    total_rows INTEGER NOT NULL DEFAULT 0,
    imported_count INTEGER NOT NULL DEFAULT 0,
    duplicate_count INTEGER NOT NULL DEFAULT 0,
    invalid_count INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    UNIQUE (account_id, file_hash)
);

-- Enforce append-only semantics on audit_log
CREATE OR REPLACE FUNCTION public.finsphere_audit_log_immutable()
RETURNS trigger
LANGUAGE plpgsql
SECURITY INVOKER
SET search_path = ''
AS $$
BEGIN
    RAISE EXCEPTION 'audit_log is append-only';
END;
$$;

DROP TRIGGER IF EXISTS trg_audit_no_update ON public.audit_log;
CREATE TRIGGER trg_audit_no_update
BEFORE UPDATE ON public.audit_log
FOR EACH ROW
EXECUTE FUNCTION public.finsphere_audit_log_immutable();

DROP TRIGGER IF EXISTS trg_audit_no_delete ON public.audit_log;
CREATE TRIGGER trg_audit_no_delete
BEFORE DELETE ON public.audit_log
FOR EACH ROW
EXECUTE FUNCTION public.finsphere_audit_log_immutable();

-- Foreign-key and query performance indexes
CREATE INDEX IF NOT EXISTS idx_trans_account_date ON public.transactions (account_id, date);
CREATE INDEX IF NOT EXISTS idx_trans_category ON public.transactions (category);
CREATE INDEX IF NOT EXISTS idx_trans_approval ON public.transactions (approval_id);
CREATE INDEX IF NOT EXISTS idx_trans_reversal ON public.transactions (reversal_of);
CREATE INDEX IF NOT EXISTS idx_budgets_account_month ON public.budgets (account_id, month_year);
CREATE INDEX IF NOT EXISTS idx_goals_account ON public.savings_goals (account_id);
CREATE INDEX IF NOT EXISTS idx_approvals_teen ON public.family_approvals (teen_account_id);
CREATE INDEX IF NOT EXISTS idx_approvals_parent ON public.family_approvals (parent_account_id);
CREATE INDEX IF NOT EXISTS idx_category_limits_account ON public.category_limits (account_id);
CREATE INDEX IF NOT EXISTS idx_profiles_account ON public.profiles (account_id);
CREATE INDEX IF NOT EXISTS idx_invoices_account_status ON public.business_invoices (account_id, status);
CREATE INDEX IF NOT EXISTS idx_inventory_account ON public.business_inventory (account_id);
CREATE INDEX IF NOT EXISTS idx_alerts_account_status ON public.ai_alerts (account_id, status);
CREATE UNIQUE INDEX IF NOT EXISTS idx_alerts_dedupe ON public.ai_alerts (account_id, alert_type, related_id) WHERE related_id <> '';
CREATE INDEX IF NOT EXISTS idx_audit_entity ON public.audit_log (entity, entity_id);
CREATE INDEX IF NOT EXISTS idx_audit_ts ON public.audit_log (ts);
CREATE INDEX IF NOT EXISTS idx_payments_account ON public.payments (account_id);
CREATE INDEX IF NOT EXISTS idx_payments_status ON public.payments (status, next_retry_at);
CREATE INDEX IF NOT EXISTS idx_upi_payments_account_status ON public.upi_payments (account_id, status);
CREATE INDEX IF NOT EXISTS idx_csv_batches_account ON public.csv_import_batches (account_id);
CREATE UNIQUE INDEX IF NOT EXISTS idx_trans_account_external ON public.transactions (account_id, external_id) WHERE external_id IS NOT NULL;

-- Enable Row Level Security on every table in public and lock down public Data API access.
-- FinSphere connects server-side via Postgres credentials; anon/authenticated roles have no direct table access.
ALTER TABLE public.accounts ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.transactions ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.budgets ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.savings_goals ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.family_approvals ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.category_limits ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.profiles ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.business_invoices ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.business_inventory ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.ai_alerts ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.audit_log ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.idempotency_keys ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.learned_rules ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.payments ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.upi_payments ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.csv_import_batches ENABLE ROW LEVEL SECURITY;

REVOKE ALL ON ALL TABLES IN SCHEMA public FROM anon, authenticated;
REVOKE ALL ON FUNCTION public.finsphere_audit_log_immutable() FROM PUBLIC, anon, authenticated;

GRANT USAGE ON SCHEMA public TO service_role;
GRANT ALL ON ALL TABLES IN SCHEMA public TO service_role;
GRANT EXECUTE ON FUNCTION public.finsphere_audit_log_immutable() TO service_role;
