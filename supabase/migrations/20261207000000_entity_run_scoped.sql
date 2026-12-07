BEGIN;

-- 1. Lepas FK anak yang bergantung pada PK entity_map ----------------------
ALTER TABLE public.entity_membership DROP CONSTRAINT IF EXISTS entity_membership_record_id_fkey;
ALTER TABLE public.entity_membership DROP CONSTRAINT IF EXISTS entity_membership_record_id_key;
ALTER TABLE public.entity_membership DROP CONSTRAINT IF EXISTS entity_membership_entity_id_fkey;
ALTER TABLE public.entity_membership DROP CONSTRAINT IF EXISTS entity_membership_pkey;
ALTER TABLE public.entity_conflict DROP CONSTRAINT IF EXISTS entity_conflict_entity_id_fkey;
ALTER TABLE public.entity_conflict DROP CONSTRAINT IF EXISTS entity_conflict_record_id_l_fkey;
ALTER TABLE public.entity_conflict DROP CONSTRAINT IF EXISTS entity_conflict_record_id_r_fkey;

-- 2. entity_map ------------------------------------------------------------
ALTER TABLE public.entity_map DROP CONSTRAINT IF EXISTS entity_map_master_record_id_fkey;
ALTER TABLE public.entity_map DROP CONSTRAINT IF EXISTS entity_map_pkey;
ALTER TABLE public.entity_map ALTER COLUMN run_id SET NOT NULL;
ALTER TABLE public.entity_map ADD PRIMARY KEY (run_id, entity_id);

-- 3. entity_membership -----------------------------------------------------
ALTER TABLE public.entity_membership ALTER COLUMN run_id SET NOT NULL;
ALTER TABLE public.entity_membership ADD PRIMARY KEY (run_id, entity_id, record_id);
ALTER TABLE public.entity_membership
    ADD CONSTRAINT entity_membership_entity_fkey
    FOREIGN KEY (run_id, entity_id)
    REFERENCES public.entity_map(run_id, entity_id)
    ON DELETE CASCADE;

-- 4. master_customer_current ----------------------------------------------
ALTER TABLE public.master_customer_current DROP CONSTRAINT IF EXISTS master_customer_current_source_record_id_fkey;
ALTER TABLE public.master_customer_current DROP CONSTRAINT IF EXISTS master_customer_current_pkey;
ALTER TABLE public.master_customer_current ALTER COLUMN run_id SET NOT NULL;
ALTER TABLE public.master_customer_current ADD PRIMARY KEY (run_id, master_customer_id);

-- 5. predictions -----------------------------------------------------------
ALTER TABLE public.predictions DROP CONSTRAINT IF EXISTS predictions_record_id_l_record_id_r_key;
ALTER TABLE public.predictions
    ADD CONSTRAINT predictions_run_pair_key UNIQUE (run_id, record_id_l, record_id_r);

COMMIT;
