# Cek Kesiapan Supabase (tanpa bergantung lokal)

## Status ringkas
- Belum siap hanya dengan 6 migrasi lama di `supabase/migrations/`.
- Migrasi lama membuat baru: `predictions`, `nexus_gold_labels`, `nexus_review_decision_audit`.
- Tabel lain dipakai kode tapi dulu tidak dibuat di migrasi Supabase. Sudah ditambah:
  - `supabase/bootstrap_public.sql` (jalankan sekali, aman diulang)
  - `supabase/migrations/20260101000000_public_base_tables.sql` (base migration urutan paling awal)

## Daftar tabel yang dipakai kode (schema `public`)

| Tabel | Dipakai untuk | Dibuat migrasi lama | Status sekarang |
|---|---|---|---|
| predictions | simpan/baca hasil prediksi pasangan | ya | siap |
| nexus_review_decision_audit | catatan keputusan review | ya | siap |
| nexus_gold_labels | label emas manusia | ya | siap |
| dedup_outputs | pasangan pair + keputusan (punya pair_id) | tidak (hanya diubah) | dibuat di bootstrap/base |
| review_queue_records | status antrian review per pair | tidak | dibuat di bootstrap/base |
| entity_map | grup/entity per run | tidak (hanya diubah) | dibuat di bootstrap/base |
| entity_membership | anggota record tiap entity | tidak (hanya diubah) | dibuat di bootstrap/base |
| master_customer_current | data utama entity untuk tampilan | tidak (hanya diubah) | dibuat di bootstrap/base |
| entity_conflict | daftar konflik entity | tidak | dibuat di bootstrap/base |
| customers | data sumber record (join tampilan entity) | tidak | dibuat di bootstrap/base |
| processed_customers | data standar (preview/ingest) | tidak | dibuat di bootstrap/base |

## Kolom minimum yang diharapkan kode (bukti: api/app.py)

- dedup_outputs: pair_id, record_id_l, record_id_r, match_probability, match_weight, decision, model_version, created_at
- review_queue_records: review_id, pair_id, status, reviewer, review_reason, reviewed_at, created_at (unik per pair_id)
- entity_map: entity_id, master_record_id, entity_status, run_id, updated_at
- entity_membership: entity_id, record_id, membership_source, run_id, created_at
- master_customer_current: source_record_id, email, phone_number, city, run_id (+ kolom identitas lain)
- entity_conflict: conflict_id, entity_id, record_id_l, record_id_r, conflict_type, description, status, created_at
- customers: record_id, first_name, last_name, email, phone_number, dob, address, city, state, country
- processed_customers: record_id, customer_id, first_name_std..dob_std, processed_at

## Cara pakai (Supabase baru/kosong)
1. Jalankan `supabase/bootstrap_public.sql` di SQL Editor Supabase (atau jalankan migrasi urut dari `20260101000000_public_base_tables.sql`).
2. Jalankan migrasi sisanya urut waktu (`20260705...` s/d `20261207...`).
3. Isi variabel lingkungan: `SUPABASE_URL`, `SUPABASE_PUBLISHABLE_KEY`/`SUPABASE_ANON_KEY`, `SUPABASE_DATABASE_URL`, `SUPABASE_PASSWORD`.
4. Cek endpoint: `/api/supabase/status` dan `/api/supabase/tables`.

## Yang sudah diubah agar tidak bergantung lokal
- Prediksi: default baca dari Supabase (PREDICTIONS_FULL_SOURCE default supabase). File outputs/splink_predictions.parquet jadi cache opsional.
- Keputusan review: tetap disimpan ke Supabase (audit/predictions); tulis file lokal hanya cache opsional.
- Job registry: baca/tulis utama ke tabel Supabase public.job_registry; file data/job_registry.json jadi cache opsional.
- Tabel job_registry ditambah di bootstrap/migrasi (20261215010000_job_registry.sql).

## Yang masih bergantung lokal (sisa)
- Artefak pipeline besar (file parquet/csv di outputs/, data/uploads/) masih lokal. Untuk lepas penuh, perlu simpan artefak ke storage (mis. Supabase Storage) dan ubah alur baca file.
- Skema lokal docker (docker/init.sql, skema splink_data) beda dari Supabase public; jangan dipakai langsung ke Supabase.

## Batasan cek ini
- Daftar kolom diambil dari pemakaian kode di pi/app.py (dibaca statis), bukan dari introspeksi database Supabase produksi yang sedang jalan.
- Kalau Supabase produksi sudah punya tabel dengan bentuk berbeda, jalankan bootstrap (idempoten) lalu cek kolom yang bentrok secara manual.
