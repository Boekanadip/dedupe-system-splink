-- Review decisions: append-only audit for human decisions.
-- Nexus already has nexus_review_decision_audit; this migration adds compatible columns/indexes
-- and a view-like contract. Keep nexus_review_decision_audit as canonical audit table.

ALTER TABLE public.nexus_review_decision_audit
    ADD COLUMN IF NOT EXISTS pair_key TEXT,
    ADD COLUMN IF NOT EXISTS updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    ADD COLUMN IF NOT EXISTS source TEXT NOT NULL DEFAULT 'review_ui';

UPDATE public.nexus_review_decision_audit
SET pair_key = CASE
    WHEN record_id_l <= record_id_r THEN record_id_l || '|' || record_id_r
    ELSE record_id_r || '|' || record_id_l
END
WHERE pair_key IS NULL;

CREATE INDEX IF NOT EXISTS idx_nexus_review_audit_pair_key
    ON public.nexus_review_decision_audit(pair_key, created_at DESC);

COMMENT ON TABLE public.nexus_review_decision_audit IS
    'Append-only audit of human review decisions. MATCH/NO_MATCH may be promoted to gold_labels; REVIEW stays audit-only.';
