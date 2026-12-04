-- Gold labels: human-verified pair labels for evaluation/training.
-- Separate from review audit (event log). Only MATCH/NO_MATCH become gold.
-- split: deterministic hash default; holdout (eval) must not be used for tuning.

CREATE TABLE IF NOT EXISTS public.gold_labels (
    label_id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    pair_key TEXT NOT NULL,
    record_id_l TEXT NOT NULL,
    record_id_r TEXT NOT NULL,
    label TEXT NOT NULL CHECK (label IN ('MATCH', 'NO_MATCH')),
    source TEXT NOT NULL DEFAULT 'review_ui' CHECK (source IN ('review_ui', 'import', 'migration', 'api')),
    reviewer TEXT,
    reason TEXT NOT NULL DEFAULT '',
    reviewed_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    model_version TEXT,
    prediction_at_decision DOUBLE PRECISION CHECK (prediction_at_decision IS NULL OR prediction_at_decision BETWEEN 0 AND 1),
    split TEXT NOT NULL CHECK (split IN ('train', 'eval')),
    split_method TEXT NOT NULL DEFAULT 'hash_v1' CHECK (split_method IN ('hash_v1', 'manual')),
    is_active BOOLEAN NOT NULL DEFAULT TRUE,
    superseded_by UUID REFERENCES public.gold_labels(label_id) ON DELETE SET NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    CONSTRAINT gold_labels_pair_order CHECK (record_id_l <= record_id_r)
);

CREATE UNIQUE INDEX IF NOT EXISTS uq_gold_labels_active_pair
    ON public.gold_labels(pair_key) WHERE is_active;
CREATE INDEX IF NOT EXISTS idx_gold_labels_split_active
    ON public.gold_labels(split, is_active);
CREATE INDEX IF NOT EXISTS idx_gold_labels_reviewed_at
    ON public.gold_labels(reviewed_at DESC);

COMMENT ON TABLE public.gold_labels IS
    'Curated human labels for dedup evaluation/training. Holdout split=eval must not be used for threshold tuning or retraining.';
