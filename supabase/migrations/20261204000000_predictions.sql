BEGIN;

CREATE TABLE IF NOT EXISTS public.predictions (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    record_id_l TEXT NOT NULL CHECK (length(trim(record_id_l)) > 0),
    record_id_r TEXT NOT NULL CHECK (length(trim(record_id_r)) > 0),
    match_probability DOUBLE PRECISION
        CHECK (match_probability IS NULL OR match_probability BETWEEN 0 AND 1),
    decision TEXT NOT NULL
        CHECK (decision IN ('MATCH', 'NON_MATCH', 'REVIEW')),
    model_version TEXT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    UNIQUE (record_id_l, record_id_r)
);

CREATE INDEX IF NOT EXISTS idx_predictions_decision
    ON public.predictions(decision);
CREATE INDEX IF NOT EXISTS idx_predictions_updated_at
    ON public.predictions(updated_at DESC);

ALTER TABLE public.predictions ENABLE ROW LEVEL SECURITY;
REVOKE ALL ON TABLE public.predictions
    FROM PUBLIC, anon, authenticated, service_role;

COMMENT ON TABLE public.predictions IS
    'Splink prediction pairs, migrated from outputs/splink_predictions.parquet.';

COMMIT;
