BEGIN;

-- Add run_id to predictions table (links to job registry)
ALTER TABLE public.predictions ADD COLUMN IF NOT EXISTS run_id UUID;
UPDATE public.predictions SET run_id = '00000000-0000-0000-0000-000000000001' WHERE run_id IS NULL;

-- Add run_id to entity_map table
ALTER TABLE public.entity_map ADD COLUMN IF NOT EXISTS run_id UUID;
UPDATE public.entity_map SET run_id = '00000000-0000-0000-0000-000000000001' WHERE run_id IS NULL;

-- Add run_id to entity_membership table
ALTER TABLE public.entity_membership ADD COLUMN IF NOT EXISTS run_id UUID;
UPDATE public.entity_membership SET run_id = '00000000-0000-0000-0000-000000000001' WHERE run_id IS NULL;

-- Add run_id to master_customer_current table
ALTER TABLE public.master_customer_current ADD COLUMN IF NOT EXISTS run_id UUID;
UPDATE public.master_customer_current SET run_id = '00000000-0000-0000-0000-000000000001' WHERE run_id IS NULL;

-- Add run_id to gold_labels table (if it exists)
DO $$
BEGIN
    IF EXISTS (SELECT 1 FROM information_schema.tables WHERE table_schema = 'public' AND table_name = 'gold_labels') THEN
        ALTER TABLE public.gold_labels ADD COLUMN IF NOT EXISTS run_id UUID;
        UPDATE public.gold_labels SET run_id = '00000000-0000-0000-0000-000000000001' WHERE run_id IS NULL;
    END IF;
END$$;

-- Add run_id to nexus_review_decision_audit table (if it exists)
DO $$
BEGIN
    IF EXISTS (SELECT 1 FROM information_schema.tables WHERE table_schema = 'public' AND table_name = 'nexus_review_decision_audit') THEN
        ALTER TABLE public.nexus_review_decision_audit ADD COLUMN IF NOT EXISTS run_id UUID;
        UPDATE public.nexus_review_decision_audit SET run_id = '00000000-0000-0000-0000-000000000001' WHERE run_id IS NULL;
    END IF;
END$$;

-- Create index on run_id for faster filtering
CREATE INDEX IF NOT EXISTS idx_predictions_run_id ON public.predictions(run_id);
CREATE INDEX IF NOT EXISTS idx_entity_map_run_id ON public.entity_map(run_id);
CREATE INDEX IF NOT EXISTS idx_entity_membership_run_id ON public.entity_membership(run_id);
CREATE INDEX IF NOT EXISTS idx_master_customer_run_id ON public.master_customer_current(run_id);

COMMENT ON TABLE public.predictions IS 'Splink prediction pairs, migrated from outputs/splink_predictions.parquet. Linked to job run.';
COMMENT ON COLUMN public.predictions.run_id IS 'UUID linking this prediction row to a job run in job_registry.json';
COMMENT ON COLUMN public.entity_map.run_id 'UUID linking entity to job run';
COMMENT ON COLUMN public.entity_membership.run_id 'UUID linking membership to job run';
COMMENT ON COLUMN public.master_customer_current.run_id 'UUID linking master customer to job run';

COMMIT;