-- Base tables untuk Supabase (schema public).
-- Dibuat paling awal agar migrasi berikutnya (ALTER/ADD run_id/PK) tidak gagal di DB kosong.
-- Idempoten: aman dilewati bila tabel sudah ada.

BEGIN;

CREATE TABLE IF NOT EXISTS public.dedup_outputs (
    pair_id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    record_id_l TEXT NOT NULL,
    record_id_r TEXT NOT NULL,
    match_probability DOUBLE PRECISION,
    match_weight DOUBLE PRECISION,
    decision TEXT NOT NULL DEFAULT 'REVIEW'
        CHECK (decision IN ('MATCH', 'NON_MATCH', 'REVIEW')),
    model_version TEXT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE UNIQUE INDEX IF NOT EXISTS ux_dedup_outputs_pair
    ON public.dedup_outputs(record_id_l, record_id_r);

CREATE TABLE IF NOT EXISTS public.review_queue_records (
    review_id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    pair_id UUID,
    status TEXT NOT NULL DEFAULT 'pending',
    reviewer TEXT,
    review_reason TEXT,
    reviewed_at TIMESTAMPTZ,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    UNIQUE (pair_id)
);

CREATE TABLE IF NOT EXISTS public.customers (
    record_id TEXT PRIMARY KEY,
    customer_id TEXT,
    first_name TEXT,
    last_name TEXT,
    email TEXT,
    phone_number TEXT,
    dob DATE,
    address TEXT,
    city TEXT,
    state TEXT,
    country TEXT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS public.processed_customers (
    record_id TEXT PRIMARY KEY,
    customer_id TEXT,
    first_name_std TEXT,
    last_name_std TEXT,
    email_std TEXT,
    phone_std TEXT,
    address_std TEXT,
    city_std TEXT,
    state_std TEXT,
    country_std TEXT,
    dob_std DATE,
    processed_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS public.entity_map (
    entity_id TEXT NOT NULL,
    master_record_id TEXT,
    entity_status TEXT NOT NULL DEFAULT 'ACTIVE',
    run_id UUID,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    PRIMARY KEY (entity_id)
);

CREATE TABLE IF NOT EXISTS public.entity_membership (
    entity_id TEXT NOT NULL,
    record_id TEXT NOT NULL,
    membership_source TEXT,
    run_id UUID,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    PRIMARY KEY (record_id)
);

CREATE TABLE IF NOT EXISTS public.master_customer_current (
    master_customer_id TEXT PRIMARY KEY,
    source_record_id TEXT,
    entity_id TEXT,
    first_name TEXT,
    last_name TEXT,
    email TEXT,
    phone_number TEXT,
    address TEXT,
    city TEXT,
    state TEXT,
    country TEXT,
    dob DATE,
    run_id UUID,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS public.entity_conflict (
    conflict_id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    entity_id TEXT,
    record_id_l TEXT,
    record_id_r TEXT,
    conflict_type TEXT,
    description TEXT,
    status TEXT NOT NULL DEFAULT 'OPEN',
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_entity_conflict_status ON public.entity_conflict(status);
CREATE INDEX IF NOT EXISTS idx_entity_conflict_entity ON public.entity_conflict(entity_id);

COMMIT;
