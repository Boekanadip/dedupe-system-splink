-- Simpan registry job di Supabase agar tidak bergantung file lokal.
BEGIN;

CREATE TABLE IF NOT EXISTS public.job_registry (
    job_id TEXT PRIMARY KEY,
    payload JSONB NOT NULL,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_job_registry_updated_at ON public.job_registry(updated_at DESC);

COMMIT;
