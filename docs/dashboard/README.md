# Dokumentasi Dashboard

## Kesimpulan

Dashboard Nexus sudah terhubung ke FastAPI untuk statistik, prediksi, review, dataset, job,
evaluasi, model, database, dan Supabase. Namun sebagian halaman masih fallback ke state lokal
atau data contoh. Status **LIVE** tidak berarti seluruh halaman memakai data produksi.

## Arsitektur aktual

```text
React/Vite
  nexus-data-intelligence-live/src/App.jsx
        |
        +-- src/services/dedupApi.js
        |
        +-- Vite proxy /api/*, /health
                    |
                 FastAPI
                 api/app.py
                    |
        +-----------+------------+
        |                        |
   artefak lokal             Supabase/PostgreSQL
   outputs/, data/, models/  opsional, berdasarkan endpoint
                    |
              src/ pipeline Splink
```

## Menjalankan

Terminal 1:

```powershell
cd C:\Users\User\Downloads\dedup-system-splink
$env:NEXUS_LOCAL_DEV_AUTH="true"
.venv\Scripts\python.exe -m uvicorn api.app:app --host 127.0.0.1 --port 8000
```

Terminal 2:

```powershell
cd C:\Users\User\Downloads\dedup-system-splink\nexus-data-intelligence-live
npm install
npm run dev
```

Buka `http://localhost:5174`.

`NEXUS_LOCAL_DEV_AUTH=true` hanya untuk loopback development. Jangan aktifkan sebagai bypass
authentication saat deployment.

## Halaman → sumber data

| Halaman | Endpoint utama | Status |
|---|---|---|
| Overview | `/api/stats`, `/api/activity`, `/api/activity/trend` | Live bila artefak tersedia |
| Data sources | `/api/datasets`, `/api/database/*`, `/api/supabase/*` | Campuran live/fallback |
| Datasets | `/api/datasets`, `/api/datasets/upload` | Live untuk jalur backend |
| Processing | `/api/jobs`, `/api/jobs/{id}`, `/api/run-dedup` | Live bila job dijalankan |
| Review queue | `/api/pairs`, `/api/pair/{id1}/{id2}`, `/api/reviews/*` | Live; keputusan perlu audit |
| Entity management | `/api/supabase/entities`, `/api/supabase/conflicts` | Bergantung Supabase |
| Run history | `/api/jobs` | Live bila job registry tersedia |
| Model registry | `/api/model/info`, `/api/model/versions`, `/api/model/retrain` | Live untuk metadata/lifecycle |
| Evaluation | `/api/evaluation`, `/api/gold-labels` | Live bila artefak evaluasi tersedia |
| Database | `/api/database/status`, `/api/database/tables` | Bergantung konfigurasi DB |
| Settings | `/api/settings/workspace` | Live untuk workspace settings |

Daftar endpoint diverifikasi dari decorator di `api/app.py` dan pemanggilan di
`nexus-data-intelligence-live/src/services/dedupApi.js`.

## Status data yang harus terlihat

- **LIVE:** respons API berhasil dan sumber diketahui.
- **OFFLINE/UNAVAILABLE:** API atau sumber tidak tersedia.
- **SAMPLE/DEMO:** data contoh; tidak boleh dibaca sebagai metrik produksi.
- **EMPTY:** API berhasil tetapi belum ada data.
- **ERROR:** request gagal; tampilkan pesan dan langkah pemulihan.

## Kontrak penting

- `MATCH` = keputusan model, bukan bukti identitas final.
- `REVIEW` = keputusan manusia masih diperlukan.
- `NON_MATCH` = model menilai berbeda; bukan bukti mutlak.
- `record_id`, `customer_id`, dan `entity_id` berbeda.
- Review tersimpan melalui endpoint decision; jangan menganggap perubahan UI lokal sebagai
  audit trail.
- Model dan threshold harus ditampilkan bersama versi/model source saat metrik evaluasi dibaca.

## Batasan terverifikasi

- `frontend/` masih prototype terpisah. README-nya menyatakan backend, PostgreSQL, dan
  Splink belum terhubung; angka dan chart-nya sample.
- `nexus-data-intelligence-live/` lebih terintegrasi, tetapi README lama masih menyebut beberapa
  page sample. Dokumentasi ini mengikuti kode saat ini: anggap endpoint live hanya untuk route
  yang benar-benar dipanggil dan memiliki respons berhasil.
- API sangat besar (`api/app.py` > 4.600 baris). Pemisahan route belum dilakukan [NEEDS EVIDENCE]
  dan bukan bagian dokumentasi ini.
- Auth production, deployment production, dan scheduler production belum diverifikasi.

## Verifikasi manual

```powershell
Invoke-WebRequest http://127.0.0.1:8000/health
Invoke-WebRequest http://127.0.0.1:8000/api/stats
Invoke-WebRequest http://127.0.0.1:8000/api/evaluation
```

Lalu buka dashboard. Cocokkan badge status, jumlah Overview, review queue, model version,
dan Evaluation dengan respons API. Jangan menyamakan data yang tampil dengan produksi tanpa
memeriksa source dan timestamp.
