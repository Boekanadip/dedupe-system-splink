# Ringkasan untuk Pemangku Kepentingan — Ambang Penggabungan Data Pelanggan

Tanggal: 2026-12-07. Versi teknis: `docs/experiments/threshold_035_vs_084.md`.

## Intinya

Sistem saat ini hanya menggabungkan data pelanggan yang sangat yakin (yakin di atas 84%).
Ada usulan menurunkan batas keyakinan ke 35% agar lebih banyak duplikat tertangkap otomatis.

Hasil uji: usulan ini menangkap lebih banyak duplikat, dan mayoritas tambahannya memang
duplikat asli. Tetapi bukti belum cukup untuk mengubah setelan sekarang.

## Apa yang didapat

| Yang diukur | Batas sekarang (84%) | Usulan (35%) |
|---|---:|---:|
| Duplikat yang berhasil ditangkap | 83 dari 100 | 88 dari 100 |
| Penggabungan yang benar | 95 dari 100 | 95 dari 100 |
| Tambahan data yang otomatis digabung | — | +345 pasangan (+2,3%) |
| Tambahan pelanggan yang tersentuh | — | +263 pelanggan |

Angka di atas dihitung pada 3.396 pasangan yang sudah diperiksa manusia dan juga dinilai
oleh model yang aktif sekarang.

## Apa artinya bagi pekerjaan sehari-hari

- Antrean pemeriksaan manual berkurang: 345 pasangan yang tadinya harus dilihat orang
  akan langsung digabung.
- Beban tambahan ke data kecil: sekitar 2 dari 100 pasangan.
- Dari 100 pasangan yang akan otomatis digabung karena usulan ini, sekitar 89 benar.
  Artinya kira-kira 11 dari 100 bisa salah gabung.

## Kenapa belum disarankan

1. Pemeriksaan manusia selama ini hanya mencakup sebagian data, dan sebagiannya dipilih
   karena model sudah ragu. Jadi angka di atas tidak mewakili seluruh data pelanggan.
2. Belum dihitung berapa banyak "pelanggan" yang akhirnya tergabung menjadi satu orang
   padahal berbeda orang, dan apa dampaknya (tagihan, surat, riwayat pembelian).
3. Sekitar 13 dari 100 pasangan yang sudah diperiksa manusia bahkan tidak pernah dinilai
   model, jadi tidak masuk hitungan di atas.

## Yang kami butuhkan

1. Keputusan: tetap di 84% sampai ada uji pada sampel acak, bukan sampel pilihan.
2. Persetujuan untuk satu uji terbatas: jalankan usulan 35% pada salinan data, lalu audit
   8 kasus salah gabung yang muncul.
3. Setelah itu, keputusan bisa diambil dengan angka yang berlaku untuk seluruh pelanggan,
   bukan hanya untuk data yang sudah diperiksa.

## Catatan kejujuran angka

Angka 83% dan 88% berasal dari data yang sudah diperiksa manusia, dan pemeriksaan itu
tidak acak. Angka ini menunjukkan arah, bukan janji hasil. Rincian bukti ada di
`docs/experiments/evidence/threshold_eval_2026-12-07.json`.
