# Threshold MATCH 0.84 vs 0.35 — Hasil Eksperimen

Tanggal: 2026-12-07. Semua angka dihitung ulang dari artefak lokal; bukti mentah di
`docs/experiments/evidence/threshold_eval_2026-12-07.json`.

## Kesimpulan

1. Menurunkan MATCH dari 0.84 ke 0.35 menaikkan recall **82,7% → 88,0%** pada gold yang
   benar-benar tercakup prediksi aktif (n = 3.396), dengan precision **95,4% → 95,0%**
   (turun 0,4 poin persen).
2. Pasangan yang ikut auto-merge karena penurunan ini benar **89,3%** (67 benar, 8 salah;
   CI95 80,3%–94,5%). Uji McNemar pada 75 pasangan yang berubah: p = 1,0e-12.
3. Belum ada dasar untuk mengubah default. Dampak ke level entitas, biaya salah-merge di
   produksi, dan perilaku pada data di luar gold [NEEDS EVIDENCE].

## Hipotesis

Menurunkan ambang MATCH dari 0.84 ke 0.35 menambah pasangan benar yang otomatis digabung
tanpa menambah salah-merge secara berarti.

## Setup

| Komponen | Nilai | Sumber |
|---|---|---|
| Engine | Splink 5.0.0, Python + DuckDB | `outputs/splink_predictions.parquet.meta.json` |
| Model prediksi | `v20261202_145952` | idem |
| Mode | `--full`, 110.617 baris input, 722.408 pasangan | idem |
| Aturan blocking | 12 aturan | `outputs/blocking_benchmark.csv` |
| Ambang sekarang | MATCH ≥ 0.84, REVIEW ≥ 0.35 | `src/config.py` |
| Gold labels | 3.890 pasangan (1.372 match, 2.518 no_match) | `data/labels/gold_labels.csv` |
| Gold ∩ prediksi aktif | 3.396 pasangan | hitung ulang, lihat bukti |
| Cakupan blocking terhadap gold | 87,3% (494 pasangan tidak pernah jadi kandidat) | hitung ulang |

Catatan penting: gold dipilih berdasarkan perilaku model (strata), bukan sampel acak.
Angka di bawah berlaku untuk subset ini, bukan untuk seluruh populasi pasangan.

## Hasil

### Turun ke 0.35 menambah recall 5,3 poin, precision nyaris tidak bergerak
Gold ∩ prediksi aktif, n = 3.396.

| Ambang | TP | FP | FN | Precision | Recall | F1 |
|---|---:|---:|---:|---:|---:|---:|
| 0.35 | 1.112 | 58 | 152 | 0.9504 | 0.8797 | 0.9137 |
| 0.50 | 1.091 | 57 | 173 | 0.9503 | 0.8631 | 0.9046 |
| **0.84 (sekarang)** | **1.045** | **50** | **219** | **0.9543** | **0.8267** | **0.8860** |
| 0.90 | 1.040 | 47 | 224 | 0.9568 | 0.8228 | 0.8847 |

### Pasangan tambahan didominasi kasus benar
75 pasangan berpindah dari REVIEW ke MATCH: 67 `match`, 8 `no_match`.
Precision kelompok ini 89,3% (CI95 80,3%–94,5%).

### Beban tambahan kecil: +2,3% pasangan, +263 record
Prediksi penuh, 722.408 pasangan.

| Ambang | Pasangan jadi MATCH | Tambahan vs 0.84 | Record tersentuh |
|---|---:|---:|---:|
| 0.84 | 14.738 | — | 20.267 |
| 0.35 | 15.083 | +345 (+2,3%) | 20.530 (+263) |

Angka `decision = MATCH` di artefak hanya 14.193 karena 545 pasangan berprobabilitas
tinggi ditahan ke REVIEW oleh aturan bisnis (`apply_business_rules` di
`src/splink_model.py`). Artinya ambang bukan satu-satunya penentu.

### Sebagian gold tidak pernah dinilai model
494 dari 3.890 pasangan gold (12,7%) tidak ada di prediksi aktif karena di luar blocking.
Semua metrik di atas tidak menghitungnya; recall sebenarnya terhadap seluruh gold lebih
rendah dari angka tabel.

## Kenapa angka dokumen lain berbeda

| Dokumen | Angka | Masalah |
|---|---|---|
| `docs/reports/final_eval_report.md` | P/R = 0 pada semua ambang | Judul menyebut n = 3.890, tabel hanya memuat 13 pasangan |
| `outputs/threshold_report.md` | Recall 0.9976 | Berasal dari `gold_scored.parquet` (3.215 baris; 851 match), bukan gold 3.890 |
| `docs/_summary_experiment.md` | P = R = 1.0 pada 0.35 | Basis "500 pasangan"; tidak ada file label maupun skrip yang mereproduksinya [NEEDS EVIDENCE] |
| `docs/current_state.md` | 200 pasangan, model `v20261027_074552` | Basi: 722.408 pasangan, model `v20261202_145952` |

Angka 0.9976 pada `threshold_report.md` konsisten dengan `gold_scored.parquet`, tetapi
snapshot itu tidak mencatat model mana yang menghasilkan skornya. Jangan dipakai sebagai
klaim performa model aktif.

## Keterbatasan

- Gold stratified oleh perilaku model; tidak bisa diekstrapolasi ke populasi.
- `gold_scored.parquet` dan kolom `match_probability` di `gold_labels.csv` tidak punya
  provenance model. Hanya tabel "Gold ∩ prediksi aktif" yang memakai skor model aktif.
- Entity-level impact tidak dihitung ulang; perlu jalankan clustering dengan ambang 0.35
  [NEEDS EVIDENCE].
- Biaya salah-merge (mis. dua pelanggan berbeda digabung) belum dikuantifikasi.
- Satu dataset. Perilaku pada data dengan kualitas isian berbeda belum diuji.

## Langkah berikutnya

1. Jalankan clustering pada ambang 0.35 di salinan output, bandingkan jumlah entity dan
   ukuran entity terbesar. Perintah: `python -m src.clustering` dengan salinan prediksi.
2. Audit 8 false merge dari kelompok tambahan: apakah bisa dicegah business rule ringan
   (mis. konflik email) tanpa membuang true match.
3. Uji pada gold independen (sampel acak, bukan stratified) sebelum mengubah default.
4. Perbarui `docs/current_state.md` dan `outputs/threshold_report.md` agar menunjuk ke
   dokumen ini.
