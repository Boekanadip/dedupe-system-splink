# Dokumentasi

## Kesimpulan penting

Sistem memiliki dua lapisan aktif:

1. **Data science:** pipeline Python + Splink/DuckDB di `src/`.
2. **Dashboard operasional:** React di `nexus-data-intelligence-live/` + FastAPI di `api/`.

`frontend/` adalah prototype terpisah. UI-nya masih memakai data simulasi dan tidak boleh
 dianggap sebagai dashboard produksi.

## Peta dokumentasi

| Audiens | Dokumen | Kegunaan |
|---|---|---|
| Data scientist | `data_flow.md` | Alur ingestion sampai entity resolution |
| Data scientist | `blocking_rules.md` | Aturan blocking dan bukti cakupan |
| Data scientist | `comparison_levels.md` | Level pembanding Splink |
| Data scientist | `metadata_pipeline.md` | Artefak, model, dan pipeline |
| Data scientist | `training_retraining.md` | Training, retraining, dan promosi model |
| Data scientist | `experiments/threshold_035_vs_084.md` | Eksperimen ambang 0.35 vs 0.84 |
| Auditor | `experiments/evidence/threshold_eval_2026-12-07.json` | Bukti angka dan provenance |
| Stakeholder | `stakeholders/ringkasan_threshold.md` | Ringkasan bisnis minim jargon |
| Backend | `backend_handoff.md` | File output, monitoring, dan kontrak integrasi |
| Pengembang dashboard | `dashboard/README.md` | Arsitektur UI, API, status data, batasan |

## Aturan membaca hasil

- `MATCH` adalah keputusan model, bukan kebenaran terverifikasi.
- `REVIEW` perlu keputusan manusia.
- Precision, recall, F1, runtime, dan coverage hanya boleh diklaim bila sumber eksperimennya
  jelas.
- Gold label saat ini stratified berdasarkan perilaku model; metriknya tidak otomatis berlaku
  untuk seluruh populasi.
- Klaim yang belum punya bukti diberi tanda `[NEEDS EVIDENCE]`.

## Reproduksi minimum

```powershell
.venv\Scripts\python.exe -m py_compile src/*.py api/app.py
.venv\Scripts\python.exe -m pytest -q
```

Untuk evaluasi full, artefak data/model harus tersedia lokal:

```powershell
.venv\Scripts\python.exe -m src.evaluate
.venv\Scripts\python.exe -m src.threshold_eval --source gold --full
```

Perintah evaluasi dapat menulis output di `outputs/`; jangan menimpa artefak penting tanpa
menyimpan provenance run.
