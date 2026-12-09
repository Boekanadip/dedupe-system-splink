"""
Bangun entity dari `public.predictions` run terbaru.
Parquet hanya dipakai bila diberi `--predictions path`.

Jalankan:
    .venv\\Scripts\\python.exe scripts\\sync_entities_public.py
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

import pandas as pd
from psycopg2.extras import execute_values

PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT))

from api.db import get_supabase_connection  # noqa: E402
from src.config import PREDICTIONS_FULL_PATH as PREDICTIONS_PATH  # noqa: E402

DEFAULT_RUN_ID = "00000000-0000-0000-0000-000000000001"


def build_entity_map(
    predictions: pd.DataFrame, master_candidates: set[str] | None = None
) -> tuple[pd.DataFrame, pd.DataFrame]:
    master_candidates = master_candidates or set()
    edges = predictions[predictions["decision"].astype(str).str.upper() == "MATCH"]
    records = sorted(
        set(predictions["record_id_l"].astype(str))
        | set(predictions["record_id_r"].astype(str))
    )

    parent: dict[str, str] = {}

    def find(node: str) -> str:
        parent.setdefault(node, node)
        root = node
        while parent[root] != root:
            root = parent[root]
        while parent[node] != root:
            parent[node], node = root, parent[node]
        return root

    def union(a: str, b: str) -> None:
        ra, rb = find(a), find(b)
        if ra != rb:
            low, high = sorted((ra, rb))
            parent[high] = low

    for left, right in zip(edges["record_id_l"], edges["record_id_r"]):
        union(str(left), str(right))

    groups: dict[str, list[str]] = {}
    for record_id in records:
        groups.setdefault(find(record_id), []).append(record_id)

    ordered = sorted(groups.values(), key=lambda members: record_id_key(min(members)))
    entity_rows = []
    membership_rows = []
    for index, members in enumerate(ordered, start=1):
        entity_id = f"ent_{index:06d}"
        members = sorted(members, key=record_id_key)
        master = next((m for m in members if m in master_candidates), members[0])
        entity_rows.append(
            {
                "entity_id": entity_id,
                "master_record_id": master,
                "entity_status": "ACTIVE",
                "member_count": len(members),
            }
        )
        membership_rows.extend(
            {"entity_id": entity_id, "record_id": record_id}
            for record_id in members
        )

    return (
        pd.DataFrame(entity_rows, columns=["entity_id", "master_record_id", "entity_status", "member_count"]),
        pd.DataFrame(membership_rows, columns=["entity_id", "record_id"]),
    )


def record_id_key(record_id: str):
    return record_id


def master_rows(entity_map: pd.DataFrame, customers: pd.DataFrame) -> list[tuple]:

    if customers.empty:
        return []
    lookup = customers.set_index("record_id").to_dict("index")
    rows = []
    for item in entity_map.itertuples(index=False):
        source = item.master_record_id
        data = lookup.get(source)
        if not data:
            continue
        rows.append(
            (
                f"mc_{item.entity_id}",
                source,
                data.get("first_name"),
                data.get("last_name"),
                data.get("email"),
                data.get("phone_number"),
                data.get("gender"),
                data.get("dob"),
                data.get("address"),
                data.get("city"),
                data.get("state"),
                data.get("country"),
            )
        )
    return rows


def load_predictions_from_db(run_id: str | None) -> tuple[pd.DataFrame, str]:
    for attempt in range(3):
        try:
            with get_supabase_connection() as conn:
                with conn.cursor() as cur:
                    if not run_id:
                        cur.execute(
                            """
                            SELECT run_id::text
                            FROM public.predictions
                            WHERE run_id IS NOT NULL
                            ORDER BY updated_at DESC NULLS LAST
                            LIMIT 1
                            """
                        )
                        row = cur.fetchone()
                        run_id = str(row[0]) if row and row[0] else DEFAULT_RUN_ID
                    cur.execute(
                        """
                        SELECT record_id_l, record_id_r, decision
                        FROM public.predictions
                        WHERE run_id = %s
                        """,
                        (run_id,),
                    )
                    columns = [column[0] for column in cur.description]
                    rows = cur.fetchall()
            return pd.DataFrame(rows, columns=columns), run_id
        except Exception:
            if attempt == 2:
                raise
    raise RuntimeError("Predictions query failed")


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--run-id", default=None, help="Run ID di Supabase. Default: run prediksi terbaru.")
    parser.add_argument(
        "--predictions",
        default=None,
        help="Path parquet eksplisit (opsional, override). Default: baca dari Supabase.",
    )
    args = parser.parse_args()

    with get_supabase_connection() as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT * FROM public.customers")
            columns = [column[0] for column in cur.description]
            customers = pd.DataFrame(cur.fetchall(), columns=columns)

    if args.predictions:
        predictions = pd.read_parquet(args.predictions)
        run_id = args.run_id or DEFAULT_RUN_ID
        print("Sumber   : parquet (override eksplisit)")
    else:
        predictions, run_id = load_predictions_from_db(args.run_id)
        print("Sumber   : Supabase predictions (run terbaru)")

    required = {"record_id_l", "record_id_r", "decision"}
    if not required.issubset(predictions.columns):
        raise SystemExit(f"Kolom prediksi kurang: {sorted(required - set(predictions.columns))}")

    print(f"Run ID   : {run_id}")
    print(f"Pairs    : {len(predictions):,}")

    entity_map, membership = build_entity_map(
        predictions, set(customers["record_id"].astype(str)) if not customers.empty else set()
    )
    print(f"Records  : {int(entity_map['member_count'].sum()):,}")
    print(f"Entities : {len(entity_map):,}")
    print(f"Clusters >=2 : {int((entity_map['member_count'] >= 2).sum()):,}")
    print(f"Largest  : {int(entity_map['member_count'].max())}")

    with get_supabase_connection() as conn:

        with conn:
            with conn.cursor() as cur:
                cur.execute("DELETE FROM public.entity_membership WHERE run_id = %s", (run_id,))
                cur.execute("DELETE FROM public.master_customer_current WHERE run_id = %s", (run_id,))
                cur.execute(
                    """
                    DELETE FROM public.entity_conflict
                    WHERE entity_id IN (
                        SELECT entity_id FROM public.entity_map WHERE run_id = %s
                    )
                    """,
                    (run_id,),
                )
                cur.execute("DELETE FROM public.entity_map WHERE run_id = %s", (run_id,))

                execute_values(
                    cur,
                    """
                    INSERT INTO public.entity_map
                        (entity_id, master_record_id, entity_status, run_id)
                    VALUES %s
                    """,
                    [
                        (row.entity_id, row.master_record_id, row.entity_status, run_id)
                        for row in entity_map.itertuples(index=False)
                    ],
                    page_size=5000,
                )

                execute_values(
                    cur,
                    """
                    INSERT INTO public.entity_membership
                        (entity_id, record_id, membership_source, run_id)
                    VALUES %s
                    """,
                    [
                        (row.entity_id, row.record_id, "splink_match", run_id)
                        for row in membership.itertuples(index=False)
                    ],
                    page_size=5000,
                )

                masters = master_rows(entity_map, customers)
                if masters:
                    execute_values(
                        cur,
                        """
                        INSERT INTO public.master_customer_current
                            (master_customer_id, source_record_id, first_name, last_name,
                             email, phone_number, gender, dob, address, city, state,
                             country, run_id)
                        VALUES %s
                        """,
                        [row + (run_id,) for row in masters],
                        page_size=5000,
                    )
                print(f"Master rows written: {len(masters):,}")

    print("Selesai.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
