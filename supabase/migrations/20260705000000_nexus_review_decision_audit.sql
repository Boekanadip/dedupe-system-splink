BEGIN;

CREATE TABLE IF NOT EXISTS public.nexus_review_decision_audit (
    audit_id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    request_id TEXT NOT NULL UNIQUE CHECK (length(request_id) > 0),
    pair_id UUID NOT NULL
        REFERENCES public.dedup_outputs(pair_id) ON DELETE RESTRICT,
    record_id_l TEXT NOT NULL,
    record_id_r TEXT NOT NULL,
    decision TEXT NOT NULL
        CHECK (decision IN ('MATCH', 'NON_MATCH', 'REVIEW')),
    reviewer TEXT NOT NULL CHECK (length(trim(reviewer)) > 0),
    reason TEXT NOT NULL DEFAULT '',
    scope TEXT NOT NULL CHECK (scope IN ('sample', 'full')),
    match_probability DOUBLE PRECISION
        CHECK (match_probability IS NULL OR match_probability BETWEEN 0 AND 1),
    model_version TEXT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_nexus_review_audit_created_at
    ON public.nexus_review_decision_audit(created_at DESC);
CREATE INDEX IF NOT EXISTS idx_nexus_review_audit_pair_id
    ON public.nexus_review_decision_audit(pair_id, created_at DESC);

ALTER TABLE public.nexus_review_decision_audit ENABLE ROW LEVEL SECURITY;
REVOKE ALL ON TABLE public.nexus_review_decision_audit
    FROM PUBLIC, anon, authenticated, service_role;

COMMENT ON TABLE public.nexus_review_decision_audit IS
    'Append-only audit history for Nexus manual review decisions.';

COMMIT;
