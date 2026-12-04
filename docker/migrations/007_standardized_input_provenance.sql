-- Provenance for standardized input snapshots.
-- Raw values remain in source columns; *_std columns are produced by standardization.

ALTER TABLE public.processed_customers
    ADD COLUMN IF NOT EXISTS input_kind TEXT NOT NULL DEFAULT 'raw'
        CHECK (input_kind IN ('raw', 'standardized')),
    ADD COLUMN IF NOT EXISTS standardized_at TIMESTAMPTZ,
    ADD COLUMN IF NOT EXISTS standardizer_version TEXT,
    ADD COLUMN IF NOT EXISTS source_table TEXT,
    ADD COLUMN IF NOT EXISTS snapshot_hash TEXT;

CREATE INDEX IF NOT EXISTS idx_processed_customers_input_kind
    ON public.processed_customers(input_kind);
CREATE INDEX IF NOT EXISTS idx_processed_customers_snapshot_hash
    ON public.processed_customers(snapshot_hash);

COMMENT ON COLUMN public.processed_customers.input_kind IS
    'raw = requires standardization; standardized = validated *_std snapshot and must not be normalized twice.';
COMMENT ON COLUMN public.processed_customers.snapshot_hash IS
    'Content/provenance hash identifying the standardized input snapshot.';
