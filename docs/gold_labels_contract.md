# Kontrak Gold Labels & Evaluasi

Status: skema dan endpoint sudah ada di kode. Migrasi **belum** dijalankan ke Supabase.

## Tabel `public.gold_labels`

Satu baris = satu label final manusia untuk satu pasangan record.

| Kolom | Isi |
|---|---|
| `pair_key` | `record_id` kiri + `\|` + kanan, urutan alfabetis |
| `label` | `MATCH` atau `NO_MATCH` |
| `split` | `train` atau `eval` |
| `split_method` | `hash_v1` (otomatis) atau `manual` |
| `is_active` | hanya satu label aktif per pasangan |
| `superseded_by` | label lama yang diganti |
| `source` | `review_ui`, `import`, `migration`, `api` |
| `prediction_at_decision` | probabilitas model saat diputuskan |

Aturan:

- `REVIEW` tidak masuk `gold_labels`. Hanya audit.
- `split` dihitung dari hash `pair_key` (80% `train`, 20% `eval`). Bisa dioverride manual.
- Label `eval` adalah holdout. Tidak boleh dipakai tuning threshold atau retrain.
- Label aktif lama dinonaktifkan, tidak dihapus.

## Endpoint

`POST /api/gold-labels`

```json
{
  "record_id_l": "rec_1",
  "record_id_r": "rec_2",
  "label": "MATCH",
  "reason": "email dan telepon sama",
  "split": "train"
}
```

`split` opsional. Tanpa `split`, sistem memakai hash.

`GET /api/gold-labels?split=eval&active=true`

Mengembalikan label dari Supabase, beserta `split` dan `split_method`.

`POST /api/pair/{id1}/{id2}/decision`

Keputusan `MATCH`/`NON_MATCH` disimpan ke audit **dan** `gold_labels`. `REVIEW` hanya ke audit. Respons memuat `gold_label` (null bila gagal disimpan atau keputusan `REVIEW`).

`GET /api/evaluation`

Metrik hanya dari `public.gold_labels` aktif dengan `split=eval`. File CSV lama tidak lagi dipakai sebagai gold evaluasi. Bila belum ada holdout, respons `status=unavailable`.

## Migrasi

| File | Isi |
|---|---|
| `docker/migrations/005_gold_labels.sql` | tabel `gold_labels` + index |
| `docker/migrations/006_review_decisions.sql` | `pair_key`/`source`/`updated_at` di audit review |
| `docker/migrations/007_standardized_input_provenance.sql` | kolom provenance input standar |

## Input standar

Model hanya menerima data standar (`*_std`).

- Input mentah: validasi skema → `record_id` → standardisasi → snapshot standar → prediksi.
- Input standar: hanya lolos bila skema `*_std` valid dan kolom provenance terisi.
- Jangan standardisasi dua kali. Raw dan standar disimpan terpisah.
- Tabel output (`dedup_outputs`, `entity_map`, `master_customer_current`) bukan input batch baru. Untuk mencocokkan batch baru ke master, pakai mode referensi, bukan gabung balik master sebagai input.
