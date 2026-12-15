"""Gabungkan hasil batch ke data utama setelah REVIEW diputuskan.

Dry-run (default): tampilkan rencana saja.
Pakai --apply untuk menulis ke outputs utama.

Contoh:
  .venv\Scripts\python.exe scripts/merge_batch_to_main.py --batch outputs/batches/batch_001 --decisions keputusan.csv
  .venv\Scripts\python.exe scripts/merge_batch_to_main.py --batch outputs/batches/batch_001 --apply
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

from src.config import (
    ENTITY_MAP_PATH,
    MASTER_PATH,
    PROCESSED_DATA_PATH,
    active_path,
    atomic_write_parquet,
    predictions_path,
    read_meta,
    write_meta,
)
from src.model_lifecycle import latest, load_model_json
from src.splink_model import add_decision, apply_business_rules, infer_selected_columns_from_df, train_and_predict
from scripts.clustering import add_singleton_entities, cluster_matches


def _load_decisions(path: Path) -> pd.DataFrame:
    df = pd.read_csv(path)
    needed = {"record_id_l", "record_id_r", "final_decision"}
    missing = needed - set(df.columns)
    if missing:
        raise SystemExit(f"Kolom keputusan kurang: {sorted(missing)}")
    df = df.copy()
    df["record_id_l"] = df["record_id_l"].astype(str)
    df["record_id_r"] = df["record_id_r"].astype(str)
    df["final_decision"] = df["final_decision"].astype(str).str.upper().str.strip()
    valid = {"MATCH", "NON_MATCH", "REVIEW"}
    bad = set(df["final_decision"]) - valid
    if bad:
        raise SystemExit(f"Nilai final_decision tidak valid: {sorted(bad)}")
    return df[["record_id_l", "record_id_r", "final_decision"]]


def _norm_id(s: str) -> str:
    s = str(s).upper().replace("REC", "").replace("_", "").strip()
    s = s.lstrip("0") or "0"
    return s.zfill(8)


def _pair_key(df: pd.DataFrame) -> pd.Series:
    a = df["record_id_l"].astype(str)
    b = df["record_id_r"].astype(str)
    return a.where(a <= b, b) + "||" + b.where(a <= b, a)


def _apply_decisions(preds: pd.DataFrame, decisions: pd.DataFrame) -> pd.DataFrame:
    out = preds.copy()
    out["record_id_l"] = out["record_id_l"].astype(str)
    out["record_id_r"] = out["record_id_r"].astype(str)
    out["_pair"] = _pair_key(out)
    dec = decisions.copy()
    dec["_pair"] = _pair_key(dec.rename(columns={"record_id_l": "record_id_l", "record_id_r": "record_id_r"}))
    dec = dec.drop_duplicates("_pair", keep="last")
    m = out["_pair"].isin(set(dec["_pair"]))
    merged = out.merge(dec[["_pair", "final_decision"]], on="_pair", how="left")
    merged.loc[merged["final_decision"].notna(), "decision"] = merged.loc[merged["final_decision"].notna(), "final_decision"]
    merged.loc[merged["final_decision"].notna(), "review_status"] = "decided"
    merged = merged.drop(columns=["_pair", "final_decision"])
    return merged, int(m.sum())


def main() -> None:
    ap = argparse.ArgumentParser(description="Gabungkan hasil batch ke data utama.")
    ap.add_argument("--batch", required=True, help="Folder batch (outputs/batches/<nama>).")
    ap.add_argument("--decisions", default=None, help="CSV keputusan REVIEW: record_id_l,record_id_r,final_decision")
    ap.add_argument("--model", default="latest", help="Model untuk skor pasangan baru-vs-baru.")
    ap.add_argument("--allow-review", action="store_true", help="Izinkan gabung walau masih ada REVIEW.")
    ap.add_argument("--apply", action="store_true", help="Tulis ke outputs utama. Tanpa ini hanya dry-run.")
    args = ap.parse_args()

    batch_dir = Path(args.batch)
    pred_file = batch_dir / "predictions.parquet"
    new_std_file = batch_dir / "new_records_standardized.parquet"
    if not pred_file.exists():
        raise SystemExit(f"predictions.parquet tidak ditemukan: {pred_file}")
    if not new_std_file.exists():
        raise SystemExit(f"new_records_standardized.parquet tidak ditemukan: {new_std_file}. Jalankan proses batch dengan skrip terbaru.")

    batch_preds = pd.read_parquet(pred_file)
    new_std = pd.read_parquet(new_std_file)
    existing_std = pd.read_parquet(active_path(PROCESSED_DATA_PATH))
    main_preds_path = predictions_path(full=True)
    main_preds = pd.read_parquet(main_preds_path) if main_preds_path.exists() else pd.DataFrame()

    # apply human decisions to batch
    applied = 0
    if args.decisions:
        decisions = _load_decisions(Path(args.decisions))
        batch_preds, applied = _apply_decisions(batch_preds, decisions)

    unresolved = int((batch_preds["decision"] == "REVIEW").sum()) if "decision" in batch_preds.columns else 0

    # collision check (normalize IDs to catch format differences)
    existing_norm = {_norm_id(x): x for x in existing_std["record_id"].astype(str)}
    new_norm = {_norm_id(x): x for x in new_std["record_id"].astype(str)}
    collisions = set(existing_norm) & set(new_norm)
    if collisions:
        examples = [(new_norm[k], existing_norm[k]) for k in list(sorted(collisions))[:5]]
        raise SystemExit(f"Ada record_id baru yang bentrok dengan data utama (setelah normalisasi): {examples}")

    # score new-vs-new
    model_ref = latest() if args.model == "latest" else args.model
    if model_ref is None:
        raise SystemExit("Model tidak ditemukan.")
    model = load_model_json(model_ref)
    cols = infer_selected_columns_from_df(existing_std)
    new_new_preds, _ = train_and_predict(new_std, verbose=False, model=model, selected_columns=cols)
    new_new_preds["review_status"] = "pending"

    # combine
    combined_std = pd.concat([existing_std, new_std], ignore_index=True)
    combined_preds = pd.concat([main_preds, batch_preds, new_new_preds], ignore_index=True)
    # dedupe pairs
    combined_preds["_pair"] = _pair_key(combined_preds)
    combined_preds = combined_preds.drop_duplicates("_pair", keep="last").drop(columns=["_pair"])

    # rebuild entity map
    entity_map, reviews = cluster_matches(combined_preds, combined_std["record_id"].astype(str).tolist())
    entity_map = add_singleton_entities(entity_map, combined_std["record_id"].astype(str).tolist())

    if args.apply and unresolved > 0 and not args.allow_review:
        raise SystemExit(f"Masih ada {unresolved} pasangan REVIEW belum diputuskan. Isi keputusan dulu atau pakai --allow-review.")

    report = {
        "batch": str(batch_dir),
        "decisions_applied_to_batch_pairs": applied,
        "unresolved_review_in_batch": unresolved,
        "new_rows": int(len(new_std)),
        "existing_rows": int(len(existing_std)),
        "combined_rows": int(len(combined_std)),
        "main_predictions_before": int(len(main_preds)),
        "batch_predictions": int(len(batch_preds)),
        "new_vs_new_predictions": int(len(new_new_preds)),
        "combined_predictions": int(len(combined_preds)),
        "entity_count": int(entity_map["entity_id"].nunique()),
        "cluster_reviews": int(len(reviews)),
        "mode": "apply" if args.apply else "dry-run",
    }

    if not args.apply:
        print("DRY RUN (tidak menulis data utama)")
        print(json.dumps(report, indent=2, ensure_ascii=False))
        print("Jalankan lagi dengan --apply untuk menulis.")
        return

    atomic_write_parquet(combined_std, PROCESSED_DATA_PATH)
    atomic_write_parquet(combined_preds, predictions_path(full=True))
    atomic_write_parquet(entity_map, ENTITY_MAP_PATH)
    reviews_path = PROJECT_ROOT / "outputs" / "cluster_review.parquet"
    atomic_write_parquet(reviews, reviews_path)

    pred_meta = read_meta(main_preds_path)
    write_meta(predictions_path(full=True),
        artifact="splink_predictions",
        scope="full",
        input_rows=len(combined_std),
        pairs_scored=len(combined_preds),
        model_version=pred_meta.get("model_version", str(model_ref)),
        match_threshold=pred_meta.get("match_threshold"),
        review_threshold=pred_meta.get("review_threshold"),
        source="merge_batch",
        batch=str(batch_dir),
    )
    write_meta(ENTITY_MAP_PATH,
        artifact="entity_map",
        scope="full",
        input_rows=len(combined_std),
        pairs_scored=len(combined_preds),
        model_version=pred_meta.get("model_version", str(model_ref)),
        threshold=pred_meta.get("match_threshold"),
        entity_count=int(entity_map["entity_id"].nunique()),
        record_count=len(entity_map),
        source="merge_batch",
        batch=str(batch_dir),
    )

    out_report = batch_dir / "merge_report.json"
    out_report.write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")
    print("Gabung selesai")
    print(json.dumps(report, indent=2, ensure_ascii=False))
    print(f"Laporan: {out_report}")


if __name__ == "__main__":
    main()
