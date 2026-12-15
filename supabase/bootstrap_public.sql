-- Bootstrap Supabase (schema public) agar aplikasi bisa jalan tanpa DB lokal.
-- Aman dijalankan berulang (IF NOT EXISTS / ADD COLUMN IF NOT EXISTS).
-- Jalankan ini dulu pada Supabase yang masih kosong, lalu jalankan migrasi di supabase/migrations/ urut waktu.

BEGIN;

-- 1) dedup_outputs: pasangan hasil dedup yang dipakai review/audit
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
ALTER TABLE public.dedup_outputs ADD COLUMN IF NOT EXISTS pair_id UUID DEFAULT gen_random_uuid();
ALTER TABLE public.dedup_outputs ADD COLUMN IF NOT EXISTS record_id_l TEXT;
ALTER TABLE public.dedup_outputs ADD COLUMN IF NOT EXISTS record_id_r TEXT;
ALTER TABLE public.dedup_outputs ADD COLUMN IF NOT EXISTS match_probability DOUBLE PRECISION;
ALTER TABLE public.dedup_outputs ADD COLUMN IF NOT EXISTS match_weight DOUBLE PRECISION;
ALTER TABLE public.dedup_outputs ADD COLUMN IF NOT EXISTS decision TEXT;
ALTER TABLE public.dedup_outputs ADD COLUMN IF NOT EXISTS model_version TEXT;
ALTER TABLE public.dedup_outputs ADD COLUMN IF NOT EXISTS created_at TIMESTAMPTZ NOT NULL DEFAULT NOW();
CREATE UNIQUE INDEX IF NOT EXISTS ux_dedup_outputs_pair
    ON public.dedup_outputs(record_id_l, record_id_r);

-- 2) review_queue_records: status antrian review per pair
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
ALTER TABLE public.review_queue_records ADD COLUMN IF NOT EXISTS review_id UUID DEFAULT gen_random_uuid();
ALTER TABLE public.review_queue_records ADD COLUMN IF NOT EXISTS pair_id UUID;
ALTER TABLE public.review_queue_records ADD COLUMN IF NOT EXISTS status TEXT;
ALTER TABLE public.review_queue_records ADD COLUMN IF NOT EXISTS reviewer TEXT;
ALTER TABLE public.review_queue_records ADD COLUMN IF NOT EXISTS review_reason TEXT;
ALTER TABLE public.review_queue_records ADD COLUMN IF NOT EXISTS reviewed_at TIMESTAMPTZ;
ALTER TABLE public.review_queue_records ADD COLUMN IF NOT EXISTS created_at TIMESTAMPTZ NOT NULL DEFAULT NOW();

-- 3) customers: data sumber yang ditampilkan saat lihat anggota entity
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
ALTER TABLE public.customers ADD COLUMN IF NOT EXISTS record_id TEXT;
ALTER TABLE public.customers ADD COLUMN IF NOT EXISTS customer_id TEXT;
ALTER TABLE public.customers ADD COLUMN IF NOT EXISTS first_name TEXT;
ALTER TABLE public.customers ADD COLUMN IF NOT EXISTS last_name TEXT;
ALTER TABLE public.customers ADD COLUMN IF NOT EXISTS email TEXT;
ALTER TABLE public.customers ADD COLUMN IF NOT EXISTS phone_number TEXT;
ALTER TABLE public.customers ADD COLUMN IF NOT EXISTS dob DATE;
ALTER TABLE public.customers ADD COLUMN IF NOT EXISTS address TEXT;
ALTER TABLE public.customers ADD COLUMN IF NOT EXISTS city TEXT;
ALTER TABLE public.customers ADD COLUMN IF NOT EXISTS state TEXT;
ALTER TABLE public.customers ADD COLUMN IF NOT EXISTS country TEXT;

-- 4) processed_customers: data standar (untuk preview/ingest)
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

-- 5) entity_map: kepala grup entity (per run)
CREATE TABLE IF NOT EXISTS public.entity_map (
    entity_id TEXT NOT NULL,
    master_record_id TEXT,
    entity_status TEXT NOT NULL DEFAULT 'ACTIVE',
    run_id UUID,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    PRIMARY KEY (entity_id)
);
ALTER TABLE public.entity_map ADD COLUMN IF NOT EXISTS entity_id TEXT;
ALTER TABLE public.entity_map ADD COLUMN IF NOT EXISTS master_record_id TEXT;
ALTER TABLE public.entity_map ADD COLUMN IF NOT EXISTS entity_status TEXT DEFAULT 'ACTIVE';
ALTER TABLE public.entity_map ADD COLUMN IF NOT EXISTS run_id UUID;
ALTER TABLE public.entity_map ADD COLUMN IF NOT EXISTS created_at TIMESTAMPTZ NOT NULL DEFAULT NOW();
ALTER TABLE public.entity_map ADD COLUMN IF NOT EXISTS updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW();

-- 6) entity_membership: anggota tiap entity (per run)
CREATE TABLE IF NOT EXISTS public.entity_membership (
    entity_id TEXT NOT NULL,
    record_id TEXT NOT NULL,
    membership_source TEXT,
    run_id UUID,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    PRIMARY KEY (record_id)
);
ALTER TABLE public.entity_membership ADD COLUMN IF NOT EXISTS entity_id TEXT;
ALTER TABLE public.entity_membership ADD COLUMN IF NOT EXISTS record_id TEXT;
ALTER TABLE public.entity_membership ADD COLUMN IF NOT EXISTS membership_source TEXT;
ALTER TABLE public.entity_membership ADD COLUMN IF NOT EXISTS run_id UUID;
ALTER TABLE public.entity_membership ADD COLUMN IF NOT EXISTS created_at TIMESTAMPTZ NOT NULL DEFAULT NOW();

-- 7) master_customer_current: data utama per entity (dipakai tampilan entity)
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
ALTER TABLE public.master_customer_current ADD COLUMN IF NOT EXISTS master_customer_id TEXT;
ALTER TABLE public.master_customer_current ADD COLUMN IF NOT EXISTS source_record_id TEXT;
ALTER TABLE public.master_customer_current ADD COLUMN IF NOT EXISTS entity_id TEXT;
ALTER TABLE public.master_customer_current ADD COLUMN IF NOT EXISTS first_name TEXT;
ALTER TABLE public.master_customer_current ADD COLUMN IF NOT EXISTS last_name TEXT;
ALTER TABLE public.master_customer_current ADD COLUMN IF NOT EXISTS email TEXT;
ALTER TABLE public.master_customer_current ADD COLUMN IF NOT EXISTS phone_number TEXT;
ALTER TABLE public.master_customer_current ADD COLUMN IF NOT EXISTS address TEXT;
ALTER TABLE public.master_customer_current ADD COLUMN IF NOT EXISTS city TEXT;
ALTER TABLE public.master_customer_current ADD COLUMN IF NOT EXISTS state TEXT;
ALTER TABLE public.master_customer_current ADD COLUMN IF NOT EXISTS country TEXT;
ALTER TABLE public.master_customer_current ADD COLUMN IF NOT EXISTS dob DATE;
ALTER TABLE public.master_customer_current ADD COLUMN IF NOT EXISTS run_id UUID;
ALTER TABLE public.master_customer_current ADD COLUMN IF NOT EXISTS created_at TIMESTAMPTZ NOT NULL DEFAULT NOW();
ALTER TABLE public.master_customer_current ADD COLUMN IF NOT EXISTS updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW();

-- 8) entity_conflict: konflik yang perlu ditinjau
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
ALTER TABLE public.entity_conflict ADD COLUMN IF NOT EXISTS conflict_id UUID DEFAULT gen_random_uuid();
ALTER TABLE public.entity_conflict ADD COLUMN IF NOT EXISTS entity_id TEXT;
ALTER TABLE public.entity_conflict ADD COLUMN IF NOT EXISTS record_id_l TEXT;
ALTER TABLE public.entity_conflict ADD COLUMN IF NOT EXISTS record_id_r TEXT;
ALTER TABLE public.entity_conflict ADD COLUMN IF NOT EXISTS conflict_type TEXT;
ALTER TABLE public.entity_conflict ADD COLUMN IF NOT EXISTS description TEXT;
ALTER TABLE public.entity_conflict ADD COLUMN IF NOT EXISTS status TEXT DEFAULT 'OPEN';
ALTER TABLE public.entity_conflict ADD COLUMN IF NOT EXISTS created_at TIMESTAMPTZ NOT NULL DEFAULT NOW();

CREATE INDEX IF NOT EXISTS idx_entity_conflict_status ON public.entity_conflict(status);
CREATE INDEX IF NOT EXISTS idx_entity_conflict_entity ON public.entity_conflict(entity_id);

-- 9) job_registry: daftar job agar tidak bergantung file lokal
CREATE TABLE IF NOT EXISTS public.job_registry (
    job_id TEXT PRIMARY KEY,
    payload JSONB NOT NULL,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE INDEX IF NOT EXISTS idx_job_registry_updated_at ON public.job_registry(updated_at DESC);

COMMIT;
