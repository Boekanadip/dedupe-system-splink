"""Migrasi splink_predictions.parquet ke public.predictions di Supabase.

Usage:
  python scripts/migrate_predictions_to_supabase.py
  python scripts/migrate_predictions_to_supabase.py --dry-run
  python scripts/migrate_predictions_to_supabase.py --limit 1000
"""
import argparse
import json
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import pandas as pd
from dotenv import load_dotenv
from psycopg2.extras import execute_values

load_dotenv(ROOT / ".env", override=True)

PARQUET_PATH = ROOT / "outputs" / "splink_predictions.parquet"
META_PATH = ROOT / "outputs" / "splink_predictions.parquet.meta.json"
BATCH_SIZE = 5000


def read_predictions(limit=None):
    frame = pd.read_parquet(PARQUET_PATH)
    required = {"record_id_l", "record_id_r", "decision"}
    missing = sorted(required - set(frame.columns))
    if missing:
        raise ValueError(f"Kolom prediksi hilang: {missing}")
    if limit:
        frame = frame.head(limit)
    model_version = None
    if META_PATH.exists():
        try:
            model_version = json.loads(META_PATH.read_text(encoding="utf-8")).get("model_version")
        except (json.JSONDecodeError, OSError):
            pass
    return frame, model_version


def migrate(frame, model_version, dry_run=False):
    if dry_run:
        print(f"DRY RUN: {len(frame)} rows, model_version={model_version}")
        return
    from api.db import get_supabase_connection

    rows = [
        (
            str(row["record_id_l"]),
            str(row["record_id_r"]),
            None if pd.isna(row.get("match_probability")) else float(row["match_probability"]),
            str(row["decision"]),
            model_version,
        )
        for _, row in frame.iterrows()
    ]
    with get_supabase_connection() as conn:
        with conn:
            with conn.cursor() as cur:
                cur.execute("""
                    CREATE TABLE IF NOT EXISTS public.predictions (
                        id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
                        record_id_l TEXT NOT NULL,
                        record_id_r TEXT NOT NULL,
                        match_probability DOUBLE PRECISION,
                        decision TEXT NOT NULL CHECK (decision IN ('MATCH','NON_MATCH','REVIEW')),
                        model_version TEXT,
                        created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                        updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                        UNIQUE (record_id_l, record_id_r)
                    )
                """)
                execute_values(
                    cur,
                    """
                    INSERT INTO public.predictions
                        (record_id_l, record_id_r, match_probability, decision, model_version)
                    VALUES %s
                    ON CONFLICT (record_id_l, record_id_r) DO UPDATE
                    SET match_probability = EXCLUDED.match_probability,
                        decision = EXCLUDED.decision,
                        model_version = EXCLUDED.model_version,
                        updated_at = NOW()
                    """,
                    rows,
                    page_size=BATCH_SIZE,
                )
                cur.execute("SELECT COUNT(*) FROM public.predictions")
                total = cur.fetchone()[0]
    print(f"Migrated {len(rows)} rows. Total in public.predictions: {total}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--limit", type=int, default=None)
    args = parser.parse_args()
    frame, model_version = read_predictions(args.limit)
    migrate(frame, model_version, args.dry_run)
