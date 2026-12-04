BEGIN;

CREATE TABLE IF NOT EXISTS public.nexus_gold_labels (
    label_id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    record_id_l TEXT NOT NULL CHECK (length(trim(record_id_l)) > 0),
    record_id_r TEXT NOT NULL CHECK (length(trim(record_id_r)) > 0),
    label TEXT NOT NULL CHECK (label IN ('MATCH', 'NON_MATCH')),
    reviewer TEXT NOT NULL CHECK (length(trim(reviewer)) > 0),
    reviewer_note TEXT NOT NULL DEFAULT '',
    used_for_training BOOLEAN NOT NULL DEFAULT FALSE,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    UNIQUE (record_id_l, record_id_r)
);

CREATE INDEX IF NOT EXISTS idx_nexus_gold_labels_pair
    ON public.nexus_gold_labels(record_id_l, record_id_r);
CREATE INDEX IF NOT EXISTS idx_nexus_gold_labels_updated_at
    ON public.nexus_gold_labels(updated_at DESC);

ALTER TABLE public.nexus_gold_labels ENABLE ROW LEVEL SECURITY;
REVOKE ALL ON TABLE public.nexus_gold_labels
    FROM PUBLIC, anon, authenticated, service_role;

COMMENT ON TABLE public.nexus_gold_labels IS
    'Human gold labels (MATCH/NON_MATCH) used for model evaluation, not for training.';

COMMIT;
