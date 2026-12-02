-- Review queue dapat berisi pair yang belum/tidak ada di public.customers
-- (mis. data mentah sebelum dibentuk master). FK ke customers memblokir
-- penyimpanan review decision karena dedup_outputs butuh record_id_l/r valid.
-- Lepas FK tersebut; integritas record tetap dijaga di pipeline, bukan DB.

ALTER TABLE public.dedup_outputs
    DROP CONSTRAINT IF EXISTS dedup_outputs_record_id_l_fkey,
    DROP CONSTRAINT IF EXISTS dedup_outputs_record_id_r_fkey;
