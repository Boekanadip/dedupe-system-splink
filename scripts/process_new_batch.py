"""Proses batch data baru tanpa melatih ulang model.

Contoh:
  .venv\\Scripts\\python.exe scripts/process_new_batch.py --input tes/new.csv --name batch_001
"""
from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime, timezone
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_ROOT))

import pandas as pd

from src.config import PROCESSED_DATA_PATH, active_path
from src.model_lifecycle import latest, load_model_json
from src.splink_model import infer_selected_columns_from_df, predict_new_records
from src.standardize import standardize


def _safe_name(name: str) -> str:
    keep = []
    for ch in name.strip():
        if ch.isalnum() or ch in ("-", "_"):
            keep.append(ch)
        elif ch.isspace():
            keep.append("_")
    out = "".join(keep).strip("_")
    return out or "batch"


def main() -> None:
    ap = argparse.ArgumentParser(description="Proses batch data baru tanpa latih ulang model.")
    ap.add_argument("--input", required=True, help="Path CSV data baru.")
    ap.add_argument("--name", default=None, help="Nama batch (default: waktu).")
    ap.add_argument("--existing", default=None, help="Parquet data lama yang sudah distandarkan.")
    ap.add_argument("--model", default="latest", help="Model version/path atau 'latest'.")
    ap.add_argument("--date-order", default="dmy", choices=["auto", "dmy", "mdy"])
    ap.add_argument("--output-dir", default=None, help="Folder hasil batch (default: outputs/batches/<name>).")
    args = ap.parse_args()

    input_path = Path(args.input)
    if not input_path.exists():
        raise SystemExit(f"File input tidak ditemukan: {input_path}")

    batch_name = _safe_name(args.name or datetime.now().strftime("batch_%Y%m%d_%H%M%S"))
    out_dir = Path(args.output_dir) if args.output_dir else PROJECT_ROOT / "outputs" / "batches" / batch_name
    out_dir.mkdir(parents=True, exist_ok=True)

    existing_path = Path(args.existing) if args.existing else active_path(PROCESSED_DATA_PATH)
    if not existing_path.exists():
        raise SystemExit(f"Data lama tidak ditemukan: {existing_path}")

    model_ref = latest() if args.model == "latest" else args.model
    if model_ref is None:
        raise SystemExit("Model tidak ditemukan. Latih model dulu.")
    model = load_model_json(model_ref)

    existing_std = pd.read_parquet(existing_path)
    raw = pd.read_csv(input_path)
    # lanjutkan nomor record_id setelah data lama agar tidak bentrok
    start_index = len(existing_std)
    new_std = standardize(raw, date_order=args.date_order, start_index=start_index)

    cols = infer_selected_columns_from_df(existing_std)
    preds, _ = predict_new_records(new_std, existing_std, model, selected_columns=cols, verbose=False)

    pred_path = out_dir / "predictions.parquet"
    csv_path = out_dir / "predictions.csv"
    review_path = out_dir / "review_queue.csv"
    summary_path = out_dir / "summary.json"
    new_std_path = out_dir / "new_records_standardized.parquet"

    new_std.to_parquet(new_std_path, index=False)
    preds.to_parquet(pred_path, index=False)
    show_cols = [c for c in ["record_id_l", "record_id_r", "match_probability", "match_weight", "decision", "business_rule", "review_status"] if c in preds.columns]
    preds[show_cols].to_csv(csv_path, index=False)
    review = preds[preds["decision"] == "REVIEW"] if "decision" in preds.columns else preds.head(0)
    review[show_cols].to_csv(review_path, index=False)

    decisions = preds["decision"].value_counts().to_dict() if "decision" in preds.columns else {}
    summary = {
        "batch_name": batch_name,
        "created_at": datetime.now(timezone.utc).isoformat(),
        "input_file": str(input_path),
        "existing_file": str(existing_path),
        "model": str(model_ref),
        "new_rows": int(len(new_std)),
        "existing_rows": int(len(existing_std)),
        "scored_pairs": int(len(preds)),
        "decisions": decisions,
        "outputs": {
            "predictions_parquet": str(pred_path),
            "predictions_csv": str(csv_path),
            "review_queue_csv": str(review_path),
            "new_records_standardized": str(new_std_path),
        },
    }
    summary_path.write_text(json.dumps(summary, indent=2, ensure_ascii=False), encoding="utf-8")

    print("Batch selesai")
    print(f"Nama batch: {batch_name}")
    print(f"Data baru: {len(new_std)}")
    print(f"Data lama: {len(existing_std)}")
    print(f"Pasangan dinilai: {len(preds)}")
    print(f"Keputusan: {decisions}")
    print(f"Hasil: {out_dir}")


if __name__ == "__main__":
    main()
