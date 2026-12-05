-- Stage 1: Complete FinSphere Postgres schema, immutability triggers, ledger_check view, and locked RLS
-- Applied via Supabase MCP migration: stage1_schema_and_immutability

ALTER TABLE public.transactions
    ADD COLUMN IF NOT EXISTS source TEXT NOT NULL DEFAULT 'manual',
    ADD COLUMN IF NOT EXISTS external_id TEXT DEFAULT NULL;

CREATE UNIQUE INDEX IF NOT EXISTS idx_trans_account_external
    ON public.transactions (account_id, external_id)
    WHERE external_id IS NOT NULL;

ALTER TABLE public.family_approvals
    ADD COLUMN IF NOT EXISTS expires_at TEXT DEFAULT NULL,
    ADD COLUMN IF NOT EXISTS linked_tx_id TEXT DEFAULT NULL;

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

CREATE INDEX IF NOT EXISTS idx_upi_payments_account_status
    ON public.upi_payments (account_id, status);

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

CREATE INDEX IF NOT EXISTS idx_csv_batches_account
    ON public.csv_import_batches (account_id);

CREATE TABLE IF NOT EXISTS public.app_users (
    id TEXT PRIMARY KEY,
    username TEXT NOT NULL UNIQUE,
    email TEXT NOT NULL UNIQUE,
    display_name TEXT NOT NULL,
    role TEXT NOT NULL CHECK (role IN ('individual', 'parent', 'teen', 'business_owner')),
    password_hash TEXT NOT NULL,
    primary_account_id TEXT REFERENCES public.accounts(id) ON DELETE SET NULL,
    failed_login_attempts INTEGER NOT NULL DEFAULT 0,
    locked_until TEXT DEFAULT NULL,
    created_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_app_users_account
    ON public.app_users (primary_account_id);

CREATE TABLE IF NOT EXISTS public.family_links (
    id TEXT PRIMARY KEY,
    parent_user_id TEXT NOT NULL REFERENCES public.app_users(id) ON DELETE CASCADE,
    teen_user_id TEXT NOT NULL REFERENCES public.app_users(id) ON DELETE CASCADE,
    parent_account_id TEXT NOT NULL REFERENCES public.accounts(id) ON DELETE CASCADE,
    teen_account_id TEXT NOT NULL REFERENCES public.accounts(id) ON DELETE CASCADE,
    created_at TEXT NOT NULL,
    UNIQUE (parent_user_id, teen_user_id)
);

CREATE INDEX IF NOT EXISTS idx_family_links_parent ON public.family_links (parent_user_id, parent_account_id);
CREATE INDEX IF NOT EXISTS idx_family_links_teen ON public.family_links (teen_user_id, teen_account_id);

CREATE TABLE IF NOT EXISTS public.payment_attempts (
    id TEXT PRIMARY KEY,
    payment_id TEXT NOT NULL REFERENCES public.payments(id) ON DELETE CASCADE,
    attempt_number INTEGER NOT NULL,
    status TEXT NOT NULL,
    error_message TEXT DEFAULT '',
    attempted_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_payment_attempts_payment
    ON public.payment_attempts (payment_id, attempt_number);

CREATE TABLE IF NOT EXISTS public.feed_events (
    id TEXT PRIMARY KEY,
    provider TEXT NOT NULL,
    event_id TEXT NOT NULL,
    event_type TEXT NOT NULL,
    account_id TEXT REFERENCES public.accounts(id) ON DELETE SET NULL,
    payload_json TEXT NOT NULL,
    signature TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'received',
    linked_payment_id TEXT DEFAULT NULL,
    created_at TEXT NOT NULL,
    UNIQUE (provider, event_id)
);

CREATE INDEX IF NOT EXISTS idx_feed_events_account_status
    ON public.feed_events (account_id, status);

CREATE TABLE IF NOT EXISTS public.notifications (
    id TEXT PRIMARY KEY,
    account_id TEXT NOT NULL REFERENCES public.accounts(id) ON DELETE CASCADE,
    user_id TEXT REFERENCES public.app_users(id) ON DELETE CASCADE,
    category TEXT NOT NULL,
    severity TEXT NOT NULL DEFAULT 'info',
    title TEXT NOT NULL,
    message TEXT NOT NULL,
    dedupe_key TEXT DEFAULT NULL,
    is_read BOOLEAN NOT NULL DEFAULT FALSE,
    created_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_notifications_user_read
    ON public.notifications (user_id, is_read, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_notifications_account
    ON public.notifications (account_id, created_at DESC);
CREATE UNIQUE INDEX IF NOT EXISTS idx_notifications_dedupe
    ON public.notifications (account_id, dedupe_key)
    WHERE dedupe_key IS NOT NULL;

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
FOR EACH ROW EXECUTE FUNCTION public.finsphere_audit_log_immutable();

DROP TRIGGER IF EXISTS trg_audit_no_delete ON public.audit_log;
CREATE TRIGGER trg_audit_no_delete
BEFORE DELETE ON public.audit_log
FOR EACH ROW EXECUTE FUNCTION public.finsphere_audit_log_immutable();

CREATE OR REPLACE FUNCTION public.finsphere_transactions_immutable()
RETURNS trigger
LANGUAGE plpgsql
SECURITY INVOKER
SET search_path = ''
AS $$
BEGIN
    IF TG_OP = 'DELETE' THEN
        RAISE EXCEPTION 'transactions ledger is append-only; use a reversal row';
    END IF;
    IF NEW.amount IS DISTINCT FROM OLD.amount OR NEW.account_id IS DISTINCT FROM OLD.account_id THEN
        RAISE EXCEPTION 'transactions amount and account_id are immutable; post a reversal row';
    END IF;
    RETURN NEW;
END;
$$;

DROP TRIGGER IF EXISTS trg_tx_no_delete ON public.transactions;
CREATE TRIGGER trg_tx_no_delete
BEFORE DELETE ON public.transactions
FOR EACH ROW EXECUTE FUNCTION public.finsphere_transactions_immutable();

DROP TRIGGER IF EXISTS trg_tx_immutable_amount_account ON public.transactions;
CREATE TRIGGER trg_tx_immutable_amount_account
BEFORE UPDATE ON public.transactions
FOR EACH ROW EXECUTE FUNCTION public.finsphere_transactions_immutable();

CREATE OR REPLACE VIEW public.ledger_check
WITH (security_invoker = true) AS
SELECT
    a.id AS account_id,
    a.balance,
    COALESCE(SUM(t.amount) FILTER (WHERE t.status = 'completed'), 0)::BIGINT AS ledger_sum,
    (a.balance - COALESCE(SUM(t.amount) FILTER (WHERE t.status = 'completed'), 0))::BIGINT AS drift
FROM public.accounts a
LEFT JOIN public.transactions t ON t.account_id = a.id
GROUP BY a.id, a.balance;

ALTER TABLE public.upi_payments ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.csv_import_batches ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.app_users ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.family_links ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.payment_attempts ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.feed_events ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.notifications ENABLE ROW LEVEL SECURITY;

REVOKE ALL ON ALL TABLES IN SCHEMA public FROM anon, authenticated;
REVOKE ALL ON public.ledger_check FROM anon, authenticated;
REVOKE ALL ON FUNCTION public.finsphere_audit_log_immutable() FROM PUBLIC, anon, authenticated;
REVOKE ALL ON FUNCTION public.finsphere_transactions_immutable() FROM PUBLIC, anon, authenticated;

GRANT USAGE ON SCHEMA public TO service_role;
GRANT ALL ON ALL TABLES IN SCHEMA public TO service_role;
GRANT SELECT ON public.ledger_check TO service_role;
GRANT EXECUTE ON FUNCTION public.finsphere_audit_log_immutable() TO service_role;
GRANT EXECUTE ON FUNCTION public.finsphere_transactions_immutable() TO service_role;
