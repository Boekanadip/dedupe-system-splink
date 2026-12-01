"""Sinkron satu batch kecil dari artefak pipeline ke Supabase public.

    python scripts/sync_supabase_smoke.py --limit 100
    python scripts/sync_supabase_smoke.py --limit 100 --apply
"""
from __future__ import annotations

import argparse
import json
import math
import sys
import uuid
from datetime import datetime, timezone
from pathlib import Path

import networkx as nx
import numpy as np
import pandas as pd
from psycopg2.extras import execute_values

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from api.db import get_supabase_connection
from src.config import PROCESSED_DATA_PATH
from src.splink_model import train_and_predict

BATCH_ID = "smoke-supabase"
MEMBERSHIP_SOURCE = "splink_smoke"
STD_FIELDS = (
    "first_name_std", "last_name_std", "address_std", "city_std", "state_std",
    "email_std", "phone_std", "dob_std",
)
MASTER_IDENTITY_FIELDS = ("first_name", "last_name", "email", "phone_number", "gender")
MASTER_LOCATION_FIELDS = ("address", "city", "state", "country")


def _clean(value):
    if value is None:
        return None
    try:
        if pd.isna(value):
            return None
    except (TypeError, ValueError):
        pass
    if isinstance(value, np.generic):
        return value.item()
    if isinstance(value, pd.Timestamp):
        return value.to_pydatetime()
    return value


def _text(value):
    value = _clean(value)
    return None if value is None else str(value)


def _as_date(value):
    value = _clean(value)
    if value is None:
        return None
    parsed = pd.to_datetime(value, dayfirst=True, errors="coerce")
    return None if pd.isna(parsed) else parsed.date()


def _stable_uuid(label: str) -> str:
    return str(uuid.uuid5(uuid.NAMESPACE_URL, f"{BATCH_ID}:{label}"))


def _model_version() -> tuple[dict, str]:
    pointer = json.loads((PROJECT_ROOT / "models" / "latest.json").read_text())
    version = str(pointer["version"])
    model_path = PROJECT_ROOT / "models" / version / "model.json"
    if not model_path.exists():
        raise FileNotFoundError(model_path)
    return json.loads(model_path.read_text()), version


def _build_batch(limit: int) -> pd.DataFrame:
    frame = pd.read_parquet(PROCESSED_DATA_PATH).head(limit).copy()
    frame["record_id"] = frame["record_id"].astype(str)
    if frame.empty:
        raise ValueError("batch kosong")
    return frame


def _predict(batch: pd.DataFrame) -> tuple[pd.DataFrame, str]:
    model, version = _model_version()
    preds, _linker = train_and_predict(batch, model=model, verbose=False)
    return preds, version


def _build_pairs(preds: pd.DataFrame, now: datetime, version: str):
    pairs, reviews = [], []
    for row in preds.itertuples(index=False):
        left, right = str(row.record_id_l), str(row.record_id_r)
        if left == right:
            continue
        left, right = sorted((left, right))
        decision = str(getattr(row, "decision", "REVIEW")).upper()
        if decision not in {"MATCH", "REVIEW", "NON_MATCH"}:
            decision = "REVIEW"
        probability = _clean(getattr(row, "match_probability", None))
        if probability is None or not math.isfinite(float(probability)):
            continue
        probability = min(1.0, max(0.0, float(probability)))
        weight = _clean(getattr(row, "match_weight", None))
        pair_id = _stable_uuid(f"pair:{left}:{right}")
        pairs.append((pair_id, left, right, probability, weight, decision, version, now))
        if decision == "REVIEW":
            reviews.append((
                _stable_uuid(f"review:{pair_id}"), pair_id, "PENDING", None, None, None, now,
            ))
    return pairs, reviews


def _build_entities(batch: pd.DataFrame, preds: pd.DataFrame, now: datetime):
    by_record = {str(row.record_id): row for row in batch.itertuples(index=False)}
    graph = nx.Graph()
    graph.add_nodes_from(by_record)
    for row in preds.itertuples(index=False):
        left, right = str(row.record_id_l), str(row.record_id_r)
        if left in by_record and right in by_record and left != right:
            if str(getattr(row, "decision", "")).upper() == "MATCH":
                graph.add_edge(left, right)

    components = sorted((set(c) for c in nx.connected_components(graph)), key=min)
    entities, memberships, masters = [], [], []
    for index, component in enumerate(components, start=1):
        entity_id = _stable_uuid(f"entity:{index:06d}:{min(component)}")

        def rank(record_id):
            row = by_record[record_id]
            filled = sum(not pd.isna(getattr(row, field, None)) for field in STD_FIELDS)
            return (-filled, record_id)

        source_record_id = sorted(component, key=rank)[0]
        source = by_record[source_record_id]
        entities.append((entity_id, source_record_id, "ACTIVE", now, now))
        for record_id in sorted(component):
            memberships.append((entity_id, record_id, MEMBERSHIP_SOURCE, now))
        masters.append((
            entity_id,
            source_record_id,
            *(_text(getattr(source, field, None)) for field in MASTER_IDENTITY_FIELDS),
            _as_date(getattr(source, "dob", None)),
            *(_text(getattr(source, field, None)) for field in MASTER_LOCATION_FIELDS),
            now,
        ))
    return entities, memberships, masters


def _build_customers(batch: pd.DataFrame, now: datetime):
    rows = []
    for row in batch.itertuples(index=False):
        record_id = str(row.record_id)
        customer_id = _clean(getattr(row, "customer_id", None))
        if customer_id is None:
            customer_id = _stable_uuid(f"customer:{record_id}")
        gender = _clean(getattr(row, "gender", None))
        if gender not in {"M", "F", "Other"}:
            gender = None
        rows.append((
            record_id,
            str(customer_id),
            _clean(getattr(row, "first_name", None)),
            _clean(getattr(row, "last_name", None)),
            _clean(getattr(row, "email", None)),
            _text(getattr(row, "phone_number", None)),
            gender,
            _as_date(getattr(row, "dob", None)),
            _clean(getattr(row, "address", None)),
            _clean(getattr(row, "city", None)),
            _clean(getattr(row, "state", None)),
            _clean(getattr(row, "country", None)),
            "splink_smoke",
            BATCH_ID,
            True,
            now,
        ))
    return rows


def _upsert(cur, table: str, columns: tuple[str, ...], rows, conflict: tuple[str, ...], updates: tuple[str, ...]):
    if not rows:
        return 0
    column_sql = ", ".join(f'"{column}"' for column in columns)
    conflict_sql = ", ".join(f'"{column}"' for column in conflict)
    if updates:
        action = "DO UPDATE SET " + ", ".join(
            f'"{column}" = EXCLUDED."{column}"' for column in updates
        )
    else:
        action = "DO NOTHING"
    execute_values(
        cur,
        f"INSERT INTO public.{table} ({column_sql}) VALUES %s "
        f"ON CONFLICT ({conflict_sql}) {action}",
        rows,
        page_size=1000,
    )
    return len(rows)


def _apply(payload: dict) -> dict[str, int]:
    result: dict[str, int] = {}
    with get_supabase_connection() as conn:
        with conn.cursor() as cur:
            result["customers"] = _upsert(
                cur, "customers",
                ("record_id", "customer_id", "first_name", "last_name", "email", "phone_number",
                 "gender", "dob", "address", "city", "state", "country", "source", "batch_id",
                 "is_synthetic", "created_at"),
                payload["customers"], ("record_id",),
                ("first_name", "last_name", "email", "phone_number", "gender", "dob", "address",
                 "city", "state", "country", "batch_id"),
            )
            result["processed_customers"] = _upsert(
                cur, "processed_customers",
                ("record_id", "batch_id", "processing_status", "processed_at", "error_message", "created_at"),
                payload["processed_customers"], ("record_id",),
                ("batch_id", "processing_status", "processed_at", "error_message"),
            )
            result["dedup_outputs"] = _upsert(
                cur, "dedup_outputs",
                ("pair_id", "record_id_l", "record_id_r", "match_probability", "match_weight",
                 "decision", "model_version", "created_at"),
                payload["pairs"], ("record_id_l", "record_id_r"),
                ("match_probability", "match_weight", "decision", "model_version"),
            )
            result["review_queue_records"] = _upsert(
                cur, "review_queue_records",
                ("review_id", "pair_id", "status", "reviewer", "review_reason", "reviewed_at", "created_at"),
                payload["reviews"], ("pair_id",), (),
            )
            result["entity_map"] = _upsert(
                cur, "entity_map",
                ("entity_id", "master_record_id", "entity_status", "created_at", "updated_at"),
                payload["entities"], ("entity_id",), ("master_record_id", "entity_status", "updated_at"),
            )
            result["entity_membership"] = _upsert(
                cur, "entity_membership",
                ("entity_id", "record_id", "membership_source", "created_at"),
                payload["memberships"], ("record_id",), ("entity_id", "membership_source"),
            )
            result["master_customer_current"] = _upsert(
                cur, "master_customer_current",
                ("master_customer_id", "source_record_id", "first_name", "last_name", "email",
                 "phone_number", "gender", "dob", "address", "city", "state", "country", "last_reconciled_at"),
                payload["masters"], ("master_customer_id",),
                ("source_record_id", "first_name", "last_name", "email", "phone_number", "gender",
                 "dob", "address", "city", "state", "country", "last_reconciled_at"),
            )
        conn.commit()
    return result


def _counts() -> dict[str, int]:
    tables = (
        "customers", "processed_customers", "dedup_outputs", "review_queue_records",
        "entity_map", "entity_membership", "entity_conflict", "master_customer_current",
    )
    with get_supabase_connection() as conn:
        with conn.cursor() as cur:
            counts = {}
            for table in tables:
                cur.execute(f"SELECT COUNT(*) FROM public.{table}")
                counts[table] = cur.fetchone()[0]
            return counts


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--limit", type=int, default=100)
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args(argv)
    if args.limit < 1 or args.limit > 1000:
        raise SystemExit("--limit harus 1..1000")

    now = datetime.now(timezone.utc)
    batch = _build_batch(args.limit)
    preds, version = _predict(batch)
    pairs, reviews = _build_pairs(preds, now, version)
    entities, memberships, masters = _build_entities(batch, preds, now)
    customers = _build_customers(batch, now)
    processed = [(str(row.record_id), BATCH_ID, "PROCESSED", now, None, now) for row in batch.itertuples(index=False)]

    planned = {
        "model_version": version,
        "records": len(batch),
        "pairs": len(pairs),
        "reviews": len(reviews),
        "entities": len(entities),
        "memberships": len(memberships),
        "masters": len(masters),
    }
    print(json.dumps(planned, indent=2))

    if not args.apply:
        print("Mode uji. Tambahkan --apply untuk menulis.")
        return 0

    result = _apply({
        "customers": customers,
        "processed_customers": processed,
        "pairs": pairs,
        "reviews": reviews,
        "entities": entities,
        "memberships": memberships,
        "masters": masters,
    })
    print(json.dumps(result, indent=2))
    print(json.dumps(_counts(), indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
