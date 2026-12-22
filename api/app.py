import json
import ipaddress
import logging
import os
import re
import subprocess
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).parent.parent
sys.path.insert(0, str(PROJECT_ROOT))

import pandas as pd
import numpy as np
from fastapi import Body, FastAPI, HTTPException, Query, UploadFile, File, Form, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
import tempfile
import io
import hmac
import threading
import uuid
import urllib.error
import urllib.request
import time
import copy
from typing import Annotated
from datetime import datetime, timedelta, timezone

from src.export import csv_bytes, save_to_database
from src.splink_model import (build_dynamic_settings_from_columns,
                             infer_selected_columns_from_df,
                             add_decision_dynamic,
                             add_decision,
                             apply_business_rules,
                             DETERMINISTIC_RULES)
from src.config import (
    MATCH_THRESHOLD,
    REVIEW_THRESHOLD,
    LAMBDA_RECALL_ASSUMPTION,
    PROCESSED_DATA_PATH,
    OUTPUT_DIR,
    pipeline_locked,
    )
from starlette.concurrency import run_in_threadpool

app = FastAPI(title="CRM Entity Resolution API")
logger = logging.getLogger(__name__)

def verify_supabase_access_token(access_token: str):
    supabase_url = os.environ.get("SUPABASE_URL", "").strip().rstrip("/")
    publishable_key = (
        os.environ.get("SUPABASE_PUBLISHABLE_KEY", "").strip()
        or os.environ.get("SUPABASE_ANON_KEY", "").strip()
    )
    if not supabase_url or not publishable_key:
        raise HTTPException(
            status_code=503,
            detail="Supabase authentication is not configured",
        )

    auth_request = urllib.request.Request(
        f"{supabase_url}/auth/v1/user",
        headers={
            "apikey": publishable_key,
            "Authorization": f"Bearer {access_token}",
            "Accept": "application/json",
        },
    )
    try:
        with urllib.request.urlopen(auth_request, timeout=5) as response:
            user = json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as error:
        if error.code in (400, 401, 403):
            raise HTTPException(
                status_code=401,
                detail="Invalid or expired bearer token",
            ) from None
        raise HTTPException(
            status_code=503,
            detail="Supabase authentication service is unavailable",
        ) from error
    except (urllib.error.URLError, TimeoutError, OSError) as error:
        raise HTTPException(
            status_code=503,
            detail="Supabase authentication service is unavailable",
        ) from error

    if not isinstance(user, dict) or not isinstance(user.get("id"), str):
        raise HTTPException(status_code=401, detail="Invalid Supabase user response")
    return {"id": user["id"]}


def authenticate_supabase_user(request):
    authorization = request.headers.get("authorization", "")
    scheme, separator, access_token = authorization.partition(" ")
    if scheme.lower() != "bearer" or not separator or not access_token.strip():
        raise HTTPException(status_code=401, detail="Bearer token required")

    raw_allowlist = os.environ.get("NEXUS_ALLOWED_USER_IDS", "")
    try:
        allowed_user_ids = {
            str(uuid.UUID(user_id.strip())).lower()
            for user_id in raw_allowlist.split(",")
            if user_id.strip()
        }
    except ValueError as error:
        raise HTTPException(
            status_code=503,
            detail="NEXUS_ALLOWED_USER_IDS must contain valid UUIDs",
        ) from error
    if not allowed_user_ids:
        raise HTTPException(
            status_code=503,
            detail="NEXUS_ALLOWED_USER_IDS is not configured",
        )

    user = verify_supabase_access_token(access_token.strip())
    user_id = str(user["id"]).lower()
    if user_id not in allowed_user_ids:
        raise HTTPException(status_code=403, detail="User is not authorized")
    return {"id": user_id}


def require_api_key(request):
    user = getattr(request.state, "authenticated_user", None)
    if user:
        return user
    return authenticate_supabase_user(request)


PUBLIC_PATHS = {"/health", "/api/health"}


@app.middleware("http")
async def require_supabase_authentication(request, call_next):
    if request.method == "OPTIONS" or request.url.path in PUBLIC_PATHS:
        return await call_next(request)

    client_host = request.client.host if request.client else ""
    if (
        os.environ.get("NEXUS_LOCAL_DEV_AUTH", "").strip().lower() == "true"
        and _is_loopback_database_host(client_host)
    ):
        request.state.authenticated_user = {"id": "local-development"}
        return await call_next(request)

    try:
        request.state.authenticated_user = await run_in_threadpool(
            authenticate_supabase_user,
            request,
        )
    except HTTPException as error:
        return JSONResponse(
            status_code=error.status_code,
            content={"detail": error.detail},
        )
    return await call_next(request)

ALLOWED_ORIGINS = [
    o.strip() for o in os.environ.get(
        "CORS_ALLOWED_ORIGINS",
        "http://localhost:5174,http://127.0.0.1:5174,http://localhost:8501,http://localhost:8050,http://127.0.0.1:8501,http://127.0.0.1:8050",
    ).split(",") if o.strip()
]

ALLOW_ORIGIN_REGEX = os.environ.get("CORS_ALLOW_ORIGIN_REGEX", "").strip() or None
app.add_middleware(
    CORSMiddleware,
    allow_origins=ALLOWED_ORIGINS,
    allow_origin_regex=ALLOW_ORIGIN_REGEX,
    allow_credentials=True,
    allow_methods=["GET", "POST", "PUT", "DELETE"],
    allow_headers=["*"],
)

PREDICTIONS_PATH = PROJECT_ROOT / "outputs" / "splink_predictions.parquet"
EVALUATION_PREDICTIONS_PATH = PROJECT_ROOT / "outputs" / "splink_predictions.csv"
GOLD_LABELS_PATH = PROJECT_ROOT / "data" / "labels" / "nexus_gold_labels.csv"
REDIS_URL = os.environ.get("REDIS_URL", "").strip()
PREDICTIONS_FULL_SOURCE = os.environ.get("PREDICTIONS_FULL_SOURCE", "supabase").strip().lower()
PREDICTIONS_CACHE_KEY = "nexus:predictions:latest"
PREDICTIONS_CACHE_TTL = int(os.environ.get("PREDICTIONS_CACHE_TTL", "300"))
MODEL_PATH = PROJECT_ROOT / "models" / "latest.json"
DATASET_UPLOAD_DIR = PROJECT_ROOT / "data" / "uploads"
DATASET_REGISTRY_PATH = PROJECT_ROOT / "data" / "dataset_registry.json"
DATASET_REGISTRY_LOCK = threading.RLock()
JOB_REGISTRY_PATH = PROJECT_ROOT / "data" / "job_registry.json"
JOB_REGISTRY_LOCK = threading.RLock()
WORKSPACE_SETTINGS_PATH = PROJECT_ROOT / "data" / "workspace_settings.json"
WORKSPACE_SETTINGS_LOCK = threading.RLock()
OUTPUT_DESTINATIONS_PATH = PROJECT_ROOT / "data" / "output_destinations.json"
OUTPUT_DESTINATIONS_LOCK = threading.RLock()
CONNECTION_PROFILES_PATH = PROJECT_ROOT / "data" / "connection_profiles.json"
CONNECTION_PROFILES_LOCK = threading.RLock()
DEFAULT_OUTPUT_DESTINATIONS = [
    {
        "id": "local_parquet",
        "type": "local",
        "name": "Local Parquet",
        "config": {"path": str(OUTPUT_DIR)},
        "enabled": True,
        "builtin": True,
    },
    {
        "id": "supabase_default",
        "type": "supabase",
        "name": "Supabase (default)",
        "config": {"table": "public.dedup_outputs"},
        "enabled": True,
        "builtin": True,
    },
]
OUTPUT_DESTINATION_TYPES = {"supabase"}
SUPPORTED_ENGINES = {
    "splink_duckdb": {
        "id": "splink_duckdb",
        "name": "Splink with DuckDB",
        "version": "5.0.0",
        "enabled": True,
    },
}
DEFAULT_WORKSPACE_SETTINGS = {
    "workspace_name": "HyperData Intelligence",
    "timezone": "Asia/Jakarta",
    "default_landing_page": "dashboard",
    "date_format": "DD MMM YYYY",
    "theme": "light",
    "preserve_source_data": True,
    "require_output_confirmation": True,
    "keep_processing_audit_trail": True,
    "default_output_destination": "local_parquet",
}
WORKSPACE_SETTINGS_FIELDS = set(DEFAULT_WORKSPACE_SETTINGS)

_predictions_df = None
_customers_df = None
_predictions_mtime = None
_customers_mtime = None
_predictions_source = None
_predictions_db_failed_at = 0.0
_redis_client = None


def read_model_version():
    if not MODEL_PATH.exists():
        return None
    try:
        import json
        return json.loads(MODEL_PATH.read_text()).get("version")
    except Exception:
        return None


def clean_pair_probability(value):
    try:
        probability = float(value)
        if np.isfinite(probability):
            return probability
    except (TypeError, ValueError):
        pass
    return None


REVIEW_AUDIT_COLUMNS = (
    "request_id",
    "pair_id",
    "record_id_l",
    "record_id_r",
    "decision",
    "reviewer",
    "reason",
    "scope",
    "match_probability",
    "model_version",
    "created_at",
)


def _ensure_pair_in_dedup_outputs(conn, record_id_l, record_id_r):
    with conn.cursor() as cur:
        cur.execute(
            """
            SELECT pair_id FROM public.dedup_outputs
            WHERE (record_id_l = %s AND record_id_r = %s)
               OR (record_id_l = %s AND record_id_r = %s)
            LIMIT 1
            """,
            (record_id_l, record_id_r, record_id_r, record_id_l),
        )
        row = cur.fetchone()
        if row:
            return row[0]
        # decision NOT NULL + CHECK (MATCH/REVIEW/NON_MATCH); pakai REVIEW sebagai placeholder
        cur.execute(
            """
            INSERT INTO public.dedup_outputs
                (record_id_l, record_id_r, match_probability, match_weight, decision, model_version)
            VALUES (%s, %s, NULL, NULL, 'REVIEW', NULL)
            RETURNING pair_id
            """,
            (record_id_l, record_id_r),
        )
        return cur.fetchone()[0]


def persist_review_decision_to_supabase(record):
    """Persist the review audit and current pair decision in one transaction."""
    try:
        from api.db import get_supabase_connection

        with get_supabase_connection() as conn:
            with conn:
                with conn.cursor() as cur:
                    pair_id = _ensure_pair_in_dedup_outputs(conn, record["record_id_l"], record["record_id_r"])

                    cur.execute(
                        """
                        INSERT INTO public.nexus_review_decision_audit
                            (request_id, pair_id, record_id_l, record_id_r,
                             decision, reviewer, reason, scope,
                             match_probability, model_version)
                        VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                        ON CONFLICT (request_id) DO NOTHING
                        RETURNING request_id
                        """,
                        (
                            record["request_id"],
                            pair_id,
                            record["record_id_l"],
                            record["record_id_r"],
                            record["decision"],
                            record["reviewer"],
                            record["reason"],
                            record["scope"],
                            record["match_probability"],
                            record["model_version"],
                        ),
                    )
                    created = cur.fetchone() is not None
                    cur.execute(
                        """
                        SELECT request_id, pair_id, record_id_l, record_id_r,
                               decision, reviewer, reason, scope,
                               match_probability, model_version, created_at
                        FROM public.nexus_review_decision_audit
                        WHERE request_id = %s
                        """,
                        (record["request_id"],),
                    )
                    audit_row = cur.fetchone()
                    if not audit_row:
                        raise RuntimeError("Review audit insert could not be read back")

                    persisted_record = dict(zip(REVIEW_AUDIT_COLUMNS, audit_row))
                    persisted_record["pair_id"] = str(persisted_record["pair_id"])
                    if hasattr(persisted_record["created_at"], "isoformat"):
                        persisted_record["created_at"] = persisted_record["created_at"].isoformat()

                    if not created:
                        existing_identity = (
                            persisted_record["pair_id"],
                            persisted_record["record_id_l"],
                            persisted_record["record_id_r"],
                            persisted_record["decision"],
                            persisted_record["reviewer"],
                            persisted_record["reason"],
                            persisted_record["scope"],
                        )
                        requested_identity = (
                            str(pair_id),
                            record["record_id_l"],
                            record["record_id_r"],
                            record["decision"],
                            record["reviewer"],
                            record["reason"],
                            record["scope"],
                        )
                        if existing_identity != requested_identity:
                            raise HTTPException(
                                status_code=409,
                                detail="request_id was already used for a different review",
                            )
                        return {
                            "created": False,
                            "record": persisted_record,
                            "pair_id": str(pair_id),
                        }

                    queue_status = {
                        "MATCH": "APPROVED_MATCH",
                        "NON_MATCH": "REJECTED_MATCH",
                        "REVIEW": "DEFERRED",
                    }[record["decision"]]
                    cur.execute(
                        """
                        UPDATE public.dedup_outputs
                        SET decision = %s
                        WHERE pair_id = %s
                        """,
                        (record["decision"], pair_id),
                    )
                    cur.execute(
                        """
                        INSERT INTO public.review_queue_records
                            (review_id, pair_id, status, reviewer, review_reason,
                             reviewed_at, created_at)
                        VALUES (gen_random_uuid(), %s, %s, %s, %s, NOW(), NOW())
                        ON CONFLICT (pair_id) DO UPDATE
                        SET status = EXCLUDED.status,
                            reviewer = EXCLUDED.reviewer,
                            review_reason = EXCLUDED.review_reason,
                            reviewed_at = EXCLUDED.reviewed_at
                        """,
                        (
                            pair_id,
                            queue_status,
                            record["reviewer"],
                            record["reason"],
                        ),
                    )

        return {
            "created": True,
            "record": persisted_record,
            "pair_id": str(pair_id),
        }
    except HTTPException:
        raise
    except Exception as error:
        raise HTTPException(
            status_code=503,
            detail="Review persistence is unavailable",
        ) from error


def query_review_audit(sql, parameters=()):
    try:
        from api.db import get_supabase_connection

        with get_supabase_connection() as conn:
            with conn.cursor() as cur:
                cur.execute(sql, parameters)
                columns = [column[0] for column in cur.description]
                rows = cur.fetchall()
    except Exception as error:
        raise HTTPException(
            status_code=503,
            detail="Review audit storage is unavailable",
        ) from error

    records = []
    for row in rows:
        record = dict(zip(columns, row))
        for key, value in record.items():
            if hasattr(value, "isoformat"):
                record[key] = value.isoformat()
            elif isinstance(value, uuid.UUID):
                record[key] = str(value)
        records.append(record)
    return records


GOLD_LABEL_COLUMNS = (
    "record_id_l",
    "record_id_r",
    "label",
    "reviewer",
    "reviewer_note",
    "used_for_training",
    "updated_at",
)


def _gold_pair_key(record_id_l, record_id_r):
    return tuple(sorted([str(record_id_l).strip(), str(record_id_r).strip()]))


def _write_gold_label_local(record):
    
    import csv
    GOLD_LABELS_PATH.parent.mkdir(parents=True, exist_ok=True)
    rows = []
    if GOLD_LABELS_PATH.exists():
        with GOLD_LABELS_PATH.open("r", encoding="utf-8", newline="") as fh:
            rows = list(csv.DictReader(fh))
    key = _gold_pair_key(record["record_id_l"], record["record_id_r"])
    updated = False
    for row in rows:
        if _gold_pair_key(row.get("record_id_l", ""), row.get("record_id_r", "")) == key:
            row.update({k: str(record.get(k, "")) for k in GOLD_LABEL_COLUMNS})
            updated = True
            break
    if not updated:
        rows.append({k: str(record.get(k, "")) for k in GOLD_LABEL_COLUMNS})
    with GOLD_LABELS_PATH.open("w", encoding="utf-8", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=list(GOLD_LABEL_COLUMNS))
        writer.writeheader()
        writer.writerows(rows)


def save_gold_label_to_supabase(record):
    record = dict(record)
    record["record_id_l"] = str(record["record_id_l"]).strip()
    record["record_id_r"] = str(record["record_id_r"]).strip()
    record["label"] = str(record["label"]).upper()
    record["used_for_training"] = bool(record.get("used_for_training", False))
    record.setdefault("reviewer_note", "")
    record["updated_at"] = datetime.now(timezone.utc).isoformat()

    synced = False
    try:
        from api.db import get_supabase_connection

        with get_supabase_connection() as conn:
            with conn:
                with conn.cursor() as cur:
                    cur.execute(
                        """
                        INSERT INTO public.nexus_gold_labels
                            (record_id_l, record_id_r, label, reviewer,
                             reviewer_note, used_for_training)
                        VALUES (%s, %s, %s, %s, %s, %s)
                        ON CONFLICT (record_id_l, record_id_r) DO UPDATE
                        SET label = EXCLUDED.label,
                            reviewer = EXCLUDED.reviewer,
                            reviewer_note = EXCLUDED.reviewer_note,
                            used_for_training = EXCLUDED.used_for_training,
                            updated_at = NOW()
                        RETURNING record_id_l, record_id_r, label, reviewer,
                                  reviewer_note, used_for_training, updated_at
                        """,
                        (
                            record["record_id_l"],
                            record["record_id_r"],
                            record["label"],
                            record["reviewer"],
                            record["reviewer_note"],
                            record["used_for_training"],
                        ),
                    )
                    row = cur.fetchone()
                    synced = row is not None
                    if row:
                        persisted = dict(zip(GOLD_LABEL_COLUMNS, row))
                        if hasattr(persisted["updated_at"], "isoformat"):
                            persisted["updated_at"] = persisted["updated_at"].isoformat()
                        persisted["used_for_training"] = bool(persisted["used_for_training"])
                        record.update(persisted)
    except Exception:
        synced = False

    _write_gold_label_local(record)
    return {"record": record, "supabase_synced": synced}


def load_dashboard_gold_labels():
    
    rows = []
    try:
        rows = query_review_audit(
            """
            SELECT record_id_l, record_id_r, label, reviewer, reviewer_note,
                   used_for_training, updated_at
            FROM public.nexus_gold_labels
            """
        )
    except HTTPException:
        rows = []
    if not rows and GOLD_LABELS_PATH.exists():
        import csv
        with GOLD_LABELS_PATH.open("r", encoding="utf-8", newline="") as fh:
            rows = list(csv.DictReader(fh))

    if not rows:
        return pd.DataFrame(columns=["record_id_l", "record_id_r", "label", "used_for_training"])

    frame = pd.DataFrame(rows)
    for column in ("record_id_l", "record_id_r", "label", "reviewer", "reviewer_note"):
        if column in frame.columns:
            frame[column] = frame[column].astype(str)
    frame["used_for_training"] = (
        frame["used_for_training"].astype(str).str.lower().isin({"true", "1", "yes"})
        if "used_for_training" in frame.columns else False
    )
    frame["label"] = frame["label"].str.upper().map(
        {"MATCH": "match", "NON_MATCH": "no_match"}
    ).fillna(frame["label"].str.lower())
    frame = frame.dropna(subset=["record_id_l", "record_id_r", "label"])
    frame = frame[frame["label"].isin(["match", "no_match"])]
    frame = frame[~frame["used_for_training"]]
    return frame[["record_id_l", "record_id_r", "label"]].reset_index(drop=True)


def get_reviewed_pair_keys():
    
    cached = _REVIEWED_KEYS_CACHE.get("keys")
    if cached is not None:
        return cached
    keys = set()
    try:
        rows = query_review_audit(
            """
            SELECT record_id_l, record_id_r
            FROM public.nexus_review_decision_audit
            WHERE decision IN ('MATCH', 'NON_MATCH')
            """
        )
        for row in rows:
            keys.add(_gold_pair_key(row.get("record_id_l"), row.get("record_id_r")))
    except HTTPException:
        pass
    if not keys:
        import csv
        mirror = PROJECT_ROOT / "data" / "labels" / "nexus_review_decisions.csv"
        if mirror.exists():
            with mirror.open("r", encoding="utf-8", newline="") as fh:
                for row in csv.DictReader(fh):
                    if str(row.get("decision", "")).upper() in {"MATCH", "NON_MATCH"}:
                        keys.add(_gold_pair_key(row.get("record_id_l", ""), row.get("record_id_r", "")))
    _REVIEWED_KEYS_CACHE["keys"] = keys
    return keys


def _read_job_registry_local():
    if not JOB_REGISTRY_PATH.exists():
        return {"jobs": []}
    try:
        import json
        registry = json.loads(JOB_REGISTRY_PATH.read_text(encoding="utf-8"))
        return registry if isinstance(registry, dict) else {"jobs": []}
    except (json.JSONDecodeError, OSError):
        return {"jobs": []}


def read_job_registry():
    # Utama: Supabase. Fallback: file lokal.
    try:
        from api.db import get_supabase_connection
        with get_supabase_connection() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    SELECT payload FROM public.job_registry
                    ORDER BY updated_at DESC NULLS LAST, job_id DESC
                    """
                )
                rows = cur.fetchall()
        jobs = []
        for row in rows:
            payload = row[0]
            if isinstance(payload, str):
                import json as _json
                payload = _json.loads(payload)
            if isinstance(payload, dict):
                jobs.append(payload)
        if jobs:
            return {"jobs": jobs}
    except Exception as exc:
        logger.debug("Job registry Supabase unavailable, using local fallback: %s", exc)
    return _read_job_registry_local()


def write_job_registry(registry):
    """Simpan job registry. Utama: Supabase. File lokal: cache opsional."""
    import json
    jobs = (registry or {}).get("jobs", []) if isinstance(registry, dict) else []
    with JOB_REGISTRY_LOCK:
        # Utama: Supabase
        try:
            from api.db import get_supabase_connection
            with get_supabase_connection() as conn:
                with conn:
                    with conn.cursor() as cur:
                        for job in jobs:
                            if not isinstance(job, dict):
                                continue
                            job_id = str(job.get("id") or job.get("job_id") or "").strip()
                            if not job_id:
                                continue
                            cur.execute(
                                """
                                INSERT INTO public.job_registry (job_id, payload, updated_at)
                                VALUES (%s, %s::jsonb, NOW())
                                ON CONFLICT (job_id) DO UPDATE
                                SET payload = EXCLUDED.payload,
                                    updated_at = NOW()
                                """,
                                (job_id, json.dumps(job)),
                            )
        except Exception as exc:
            logger.warning("Job registry Supabase write failed, using local fallback: %s", exc)

        # Cache lokal (opsional, jangan gagalkan proses utama)
        try:
            JOB_REGISTRY_PATH.parent.mkdir(parents=True, exist_ok=True)
            tmp = JOB_REGISTRY_PATH.with_suffix(".tmp.json")
            tmp.write_text(json.dumps(registry, indent=2), encoding="utf-8")
            os.replace(tmp, JOB_REGISTRY_PATH)
        except Exception as exc:
            logger.warning("Local job registry cache not updated: %s", exc)

def infer_dataset_source(dataset_id: str) -> str:
    prefix = str(dataset_id or "").split("-")[0].upper()
    return "supabase" if prefix == "SB" else "file"


def _duration_seconds(value) -> float | None:
    raw = str(value or "").strip().lower().replace("detik", "s").replace("seconds", "s")
    match = re.search(r"(\d+(?:\.\d+)?)\s*s", raw)
    if match:
        return float(match.group(1))
    return None


def _verified_predictions_meta(job):
    meta_path = PREDICTIONS_PATH.with_suffix(PREDICTIONS_PATH.suffix + ".meta.json")
    if not meta_path.exists():
        return None
    try:
        meta = json.loads(meta_path.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError):
        return None
    if str(meta.get("job_id") or "") != str(job.get("id") or ""):
        return None
    if str(meta.get("source") or "") != str(job.get("dataset_id") or ""):
        return None
    return meta


def enrich_job_for_api(job):
    result = dict(job)
    result.setdefault("id", "")
    result.setdefault("dataset_name", job.get("run_name") or job.get("dataset_id") or "Dataset tidak dikenal")
    result.setdefault("dataset_source", infer_dataset_source(job.get("dataset_id", "")))
    result.setdefault("status", "Unknown")
    result.setdefault("created_at", None)
    result.setdefault("started_at", job.get("created_at"))
    result.setdefault("completion_time", None)
    result.setdefault("duration", "—")

    started = result.get("started_at") or result.get("created_at")
    seconds = _duration_seconds(result.get("duration"))
    if started and seconds is not None and not result.get("completion_time"):
        try:
            parsed = datetime.fromisoformat(str(started).replace("Z", "+00:00"))
            result["completion_time"] = (parsed + timedelta(seconds=seconds)).isoformat()
        except ValueError:
            pass

    recorded_counts = all(
        key in job and job[key] is not None
        for key in ("match_count", "review_count", "non_match_count")
    )
    if recorded_counts:
        result["decision_counts_source"] = "recorded"
    else:
        meta = _verified_predictions_meta(job)
        predictions = get_predictions() if meta else None
        if predictions is not None and "decision" in predictions.columns:
            counts = predictions["decision"].value_counts()
            result["match_count"] = int(counts.get("MATCH", 0))
            result["review_count"] = int(counts.get("REVIEW", 0))
            result["non_match_count"] = int(counts.get("NON_MATCH", 0))
            result["decision_counts_source"] = "verified_predictions"
        else:
            result["match_count"] = None
            result["review_count"] = None
            result["non_match_count"] = None
            result["decision_counts_source"] = "unavailable"

    status = str(result.get("status", "Unknown")).lower()
    stage_names = [
        "Schema validation",
        "Record ID generation",
        "Standardization",
        "Blocking",
        "Probabilistic scoring",
        "Decision & review outputs",
        "Clustering & master record",
    ]
    if status == "completed":
        result["pipeline_stages"] = [
            {"name": name, "status": "completed" if index < 6 else "not_run"}
            for index, name in enumerate(stage_names)
        ]
    else:
        stage_status = "failed" if status in {"failed", "error"} else (
            "running" if status in {"running", "processing"} else "pending"
        )
        result["pipeline_stages"] = [
            {"name": name, "status": stage_status} for name in stage_names
        ]

    if job.get("model_version"):
        result["model_version_source"] = "recorded"
    else:
        meta = _verified_predictions_meta(job)
        result["model_version"] = (meta or {}).get("model_version")
        result["model_version_source"] = "verified_predictions" if result["model_version"] else "unavailable"

    return result


def read_dataset_registry():
    if not DATASET_REGISTRY_PATH.exists():
        return {"datasets": []}
    try:
        import json
        registry = json.loads(DATASET_REGISTRY_PATH.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError) as exc:
        raise HTTPException(status_code=500, detail="Dataset registry is unreadable") from exc
    if not isinstance(registry, dict) or not isinstance(registry.get("datasets"), list):
        raise HTTPException(status_code=500, detail="Dataset registry has an invalid format")
    return registry


def read_workspace_settings():
    import json

    with WORKSPACE_SETTINGS_LOCK:
        if not WORKSPACE_SETTINGS_PATH.exists():
            return dict(DEFAULT_WORKSPACE_SETTINGS)
        try:
            data = json.loads(WORKSPACE_SETTINGS_PATH.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError) as exc:
            raise HTTPException(status_code=500, detail="Workspace settings could not be read") from exc
        if not isinstance(data, dict):
            raise HTTPException(status_code=500, detail="Workspace settings have an invalid format")
        return {
            **DEFAULT_WORKSPACE_SETTINGS,
            **{key: value for key, value in data.items() if key in WORKSPACE_SETTINGS_FIELDS},
        }


def write_workspace_settings(settings):
    import json

    with WORKSPACE_SETTINGS_LOCK:
        temporary_path = WORKSPACE_SETTINGS_PATH.with_name(
            f".{WORKSPACE_SETTINGS_PATH.name}.{uuid.uuid4().hex}.tmp"
        )
        try:
            WORKSPACE_SETTINGS_PATH.parent.mkdir(parents=True, exist_ok=True)
            temporary_path.write_text(json.dumps(settings, indent=2), encoding="utf-8")
            temporary_path.replace(WORKSPACE_SETTINGS_PATH)
        except OSError as exc:
            temporary_path.unlink(missing_ok=True)
            raise HTTPException(status_code=500, detail="Workspace settings could not be saved") from exc


def read_output_destinations():
    with OUTPUT_DESTINATIONS_LOCK:
        custom = []
        if OUTPUT_DESTINATIONS_PATH.exists():
            try:
                data = json.loads(OUTPUT_DESTINATIONS_PATH.read_text(encoding="utf-8"))
            except (json.JSONDecodeError, OSError) as exc:
                raise HTTPException(status_code=500, detail="Output destinations could not be read") from exc
            if isinstance(data, dict) and isinstance(data.get("destinations"), list):
                custom = data["destinations"]
        return [*DEFAULT_OUTPUT_DESTINATIONS, *custom]


def write_output_destinations(destinations):
    with OUTPUT_DESTINATIONS_LOCK:
        temporary_path = OUTPUT_DESTINATIONS_PATH.with_name(
            f".{OUTPUT_DESTINATIONS_PATH.name}.{uuid.uuid4().hex}.tmp"
        )
        try:
            OUTPUT_DESTINATIONS_PATH.parent.mkdir(parents=True, exist_ok=True)
            temporary_path.write_text(
                json.dumps({"destinations": destinations}, indent=2), encoding="utf-8"
            )
            temporary_path.replace(OUTPUT_DESTINATIONS_PATH)
        except OSError as exc:
            temporary_path.unlink(missing_ok=True)
            raise HTTPException(status_code=500, detail="Output destinations could not be saved") from exc


def read_connection_profiles():
    with CONNECTION_PROFILES_LOCK:
        if not CONNECTION_PROFILES_PATH.exists():
            return []
        try:
            data = json.loads(CONNECTION_PROFILES_PATH.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError) as exc:
            raise HTTPException(status_code=500, detail="Database connection profiles could not be read") from exc
        if not isinstance(data, dict) or not isinstance(data.get("connections"), list):
            raise HTTPException(status_code=500, detail="Database connection profiles have an invalid format")
        return data["connections"]


def write_connection_profiles(connections):
    with CONNECTION_PROFILES_LOCK:
        temporary_path = CONNECTION_PROFILES_PATH.with_name(
            f".{CONNECTION_PROFILES_PATH.name}.{uuid.uuid4().hex}.tmp"
        )
        try:
            CONNECTION_PROFILES_PATH.parent.mkdir(parents=True, exist_ok=True)
            temporary_path.write_text(
                json.dumps({"connections": connections}, indent=2),
                encoding="utf-8",
            )
            temporary_path.replace(CONNECTION_PROFILES_PATH)
        except OSError as exc:
            temporary_path.unlink(missing_ok=True)
            raise HTTPException(status_code=500, detail="Database connection profiles could not be saved") from exc


def normalize_database_host(value):
    if not isinstance(value, str):
        raise ValueError("host must be a hostname or IP address")
    host = value.strip().rstrip(".").lower()
    if not host or len(host) > 253 or any(char.isspace() for char in host) or any(
        char in host for char in "/\\@?#%"
    ):
        raise ValueError("host must be a valid hostname or IP address")
    try:
        return ipaddress.ip_address(host).compressed
    except ValueError:
        try:
            ascii_host = host.encode("idna").decode("ascii")
        except UnicodeError as exc:
            raise ValueError("host must be a valid hostname or IP address") from exc
        label = r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?"
        if not re.fullmatch(rf"{label}(?:\.{label})*", ascii_host):
            raise ValueError("host must be a valid hostname or IP address")
        return ascii_host


def allowed_database_hosts():
    raw_hosts = os.environ.get("NEXUS_DATABASE_ALLOWED_HOSTS", "")
    try:
        return {
            normalize_database_host(host)
            for host in raw_hosts.split(",")
            if host.strip()
        }
    except ValueError as exc:
        raise HTTPException(
            status_code=503,
            detail="NEXUS_DATABASE_ALLOWED_HOSTS contains an invalid host",
        ) from exc


def connection_encryption():
    from cryptography.fernet import Fernet

    raw_key = os.environ.get("NEXUS_CONNECTION_ENCRYPTION_KEY", "").strip()
    if not raw_key:
        raise HTTPException(
            status_code=503,
            detail="NEXUS_CONNECTION_ENCRYPTION_KEY is not configured",
        )
    try:
        return Fernet(raw_key.encode("ascii"))
    except (ValueError, UnicodeEncodeError) as exc:
        raise HTTPException(
            status_code=503,
            detail="NEXUS_CONNECTION_ENCRYPTION_KEY is invalid",
        ) from exc


def validate_connection_profile(data):
    if not isinstance(data, dict):
        raise HTTPException(status_code=422, detail="Connection profile must be an object")
    allowed_fields = {"name", "host", "port", "database", "username", "password"}
    if set(data) - allowed_fields:
        raise HTTPException(status_code=422, detail="Connection profile contains unsupported fields")

    values = {}
    for field, limit in (("name", 100), ("database", 128), ("username", 128)):
        value = data.get(field)
        if not isinstance(value, str) or not value.strip() or len(value.strip()) > limit:
            raise HTTPException(
                status_code=422,
                detail=f"{field} must be a non-empty string of at most {limit} characters",
            )
        if "\x00" in value:
            raise HTTPException(status_code=422, detail=f"{field} contains an invalid character")
        values[field] = value.strip()

    try:
        host = normalize_database_host(data.get("host"))
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    hosts = allowed_database_hosts()
    if not hosts:
        raise HTTPException(
            status_code=503,
            detail="NEXUS_DATABASE_ALLOWED_HOSTS is not configured",
        )
    if host not in hosts:
        raise HTTPException(status_code=422, detail="Database host is not allowlisted")

    port = data.get("port")
    if isinstance(port, str) and port.isdecimal():
        port = int(port)
    if type(port) is not int or not 1 <= port <= 65535:
        raise HTTPException(status_code=422, detail="port must be an integer from 1 to 65535")

    password = data.get("password")
    if not isinstance(password, str) or not password or len(password) > 4096 or "\x00" in password:
        raise HTTPException(status_code=422, detail="password must be a non-empty string of at most 4096 characters")

    values.update({"host": host, "port": port, "password": password})
    return values


def public_connection_profile(profile):
    return {
        key: profile[key]
        for key in ("id", "name", "host", "port", "database", "username")
    } | {"password_configured": bool(profile.get("encrypted_password"))}


def register_dataset(dataset):
    with DATASET_REGISTRY_LOCK:
        registry = read_dataset_registry()
        registry["datasets"].insert(0, dataset)
        DATASET_REGISTRY_PATH.parent.mkdir(parents=True, exist_ok=True)
        tmp = DATASET_REGISTRY_PATH.with_suffix(".tmp.json")
        import json
        try:
            tmp.write_text(json.dumps(registry, indent=2), encoding="utf-8")
            os.replace(tmp, DATASET_REGISTRY_PATH)
        except OSError as exc:
            tmp.unlink(missing_ok=True)
            raise HTTPException(status_code=500, detail="Could not persist dataset registry") from exc


def read_upload_frame(content, suffix):
    """Read an uploaded CSV/Parquet, auto-detecting the CSV delimiter."""
    if suffix == ".parquet":
        return pd.read_parquet(io.BytesIO(content))
    header = content[:8192].decode("utf-8-sig", errors="replace").splitlines()
    header = next((line for line in header if line.strip()), "")
    counts = {delimiter: header.count(delimiter) for delimiter in (",", ";", "\t", "|")}
    delimiter = max(counts, key=counts.get) if max(counts.values()) else ","
    return pd.read_csv(
        io.BytesIO(content),
        sep=delimiter,
        encoding="utf-8-sig",
        encoding_errors="replace",
    )


DATASET_IMPORTANT_COLUMNS = {
    "record_id": "Penanda unik tiap baris. Boleh nama lain, tapi harus dipetakan ke record_id.",
    "first_name": "Nama depan. Membantu pencocokan.",
    "last_name": "Nama belakang. Membantu pencocokan.",
}
DATASET_HELPFUL_COLUMNS = ["email", "phone", "dob", "city", "state", "country", "address"]


def build_dataset_schema_report(frame, mapping=None, source_columns=None):
    source_columns = [str(c) for c in (source_columns or frame.columns)]
    mapped_columns = [str(c) for c in frame.columns]
    mapping = mapping or {}
    issues = []

    if frame.empty:
        issues.append({
            "level": "red",
            "code": "empty",
            "message": "File tidak punya baris data.",
            "hint": "Cek isi file lalu upload ulang.",
        })

    has_record_id = "record_id" in frame.columns
    id_mapped = "record_id" in {str(v) for v in mapping.values()} or "record_id" in source_columns
    if not has_record_id:
        issues.append({
            "level": "red",
            "code": "missing_record_id",
            "message": "Belum ada kolom penanda unik baris (missing required columns: record_id).",
            "hint": "Pilih kolom id di pemetaan kolom, misalnya rcd_id dipetakan ke record_id. Jika tidak ada, sistem bisa membuat id otomatis.",
        })
    elif not id_mapped:
        issues.append({
            "level": "yellow",
            "code": "generated_record_id",
            "message": "Kolom id tidak ditemukan, jadi sistem membuat id otomatis.",
            "hint": "Kalau file punya kolom id (misalnya rcd_id), petakan ke record_id supaya hasil lebih konsisten.",
        })

    missing_name = [c for c in ("first_name", "last_name") if c not in frame.columns]
    if missing_name:
        issues.append({
            "level": "yellow",
            "code": "missing_name_columns",
            "message": "Kolom nama belum lengkap: " + ", ".join(missing_name) + ".",
            "hint": "Pemetaan kolom nama membantu hasil dedup lebih baik.",
        })

    missing_helpful = [c for c in DATASET_HELPFUL_COLUMNS if c not in frame.columns]
    if missing_helpful:
        issues.append({
            "level": "yellow",
            "code": "missing_helpful_columns",
            "message": "Kolom tambahan belum ada: " + ", ".join(missing_helpful) + ".",
            "hint": "Kolom ini tidak wajib, tapi bisa menaikkan kualitas hasil.",
        })

    unknown_columns = [c for c in mapped_columns if c not in set(DATASET_IMPORTANT_COLUMNS) | set(DATASET_HELPFUL_COLUMNS) | {"source_id"}]
    if unknown_columns:
        issues.append({
            "level": "yellow",
            "code": "extra_columns",
            "message": "Ada kolom di luar daftar yang dikenali: " + ", ".join(unknown_columns[:8]) + ("..." if len(unknown_columns) > 8 else "") + ".",
            "hint": "Kolom ini tetap disimpan, tapi tidak dipakai langsung oleh pencocokan utama.",
        })

    duplicate_record_id = 0
    empty_record_id = 0
    if has_record_id:
        record_ids = frame["record_id"].astype("string").str.strip()
        empty_record_id = int((record_ids.isna() | (record_ids == "")).sum())
        duplicate_record_id = int(record_ids.duplicated().sum())
        if empty_record_id > 0:
            issues.append({
                "level": "red",
                "code": "empty_record_id",
                "message": f"Ada {empty_record_id} baris tanpa id.",
                "hint": "Isi id yang kosong atau pakai kolom id lain.",
            })
        if duplicate_record_id > 0:
            issues.append({
                "level": "red",
                "code": "duplicate_record_id",
                "message": f"Ada {duplicate_record_id} duplicate record_id.",
                "hint": "Id tiap baris harus unik.",
            })

    has_red = any(i["level"] == "red" for i in issues)
    has_yellow = any(i["level"] == "yellow" for i in issues)
    status = "red" if has_red else "yellow" if has_yellow else "green"
    status_label = {"green": "Aman", "yellow": "Perlu dicek", "red": "Belum bisa dipakai"}[status]
    return {
        "status": status,
        "status_label": status_label,
        "can_process": not has_red,
        "issues": issues,
        "source_columns": source_columns,
        "mapped_columns": mapped_columns,
        "mapping": {str(k): str(v) for k, v in mapping.items()},
        "row_count": int(len(frame)),
        "duplicate_record_id": duplicate_record_id,
        "empty_record_id": empty_record_id,
        "missing_important_columns": [c for c in DATASET_IMPORTANT_COLUMNS if c not in frame.columns],
        "missing_helpful_columns": missing_helpful,
    }


def validate_dataset_frame(frame):
    report = build_dataset_schema_report(frame)
    if not report["can_process"]:
        red_messages = [i["message"] for i in report["issues"] if i["level"] == "red"]
        raise HTTPException(status_code=422, detail=" ".join(red_messages) or "Dataset tidak bisa dipakai.")
    return frame


def upload_targets():
    from src.config import COLUMN_MAP, DB_COLUMN_MAP

    return sorted({*COLUMN_MAP.values(), *DB_COLUMN_MAP.values(), "record_id"})


def suggest_column_mapping(columns):
    from src.config import COLUMN_MAP, DB_COLUMN_MAP

    aliases = {**DB_COLUMN_MAP}
    for canonical, source in COLUMN_MAP.items():
        aliases.setdefault(canonical, canonical)
        aliases.setdefault(source, canonical)
    # Alias umum untuk nama kolom yang sering beda.
    aliases.update({
        "record_id": "record_id",
        "recordid": "record_id",
        "rcd_id": "record_id",
        "rcdid": "record_id",
        "rec_id": "record_id",
        "recid": "record_id",
        "id": "record_id",
        "customer_id": "record_id",
        "customerid": "record_id",
        "cust_id": "record_id",
        "nama_depan": "first_name",
        "namadepan": "first_name",
        "nama_belakang": "last_name",
        "namabelakang": "last_name",
        "nama": "first_name",
        "email_address": "email",
        "no_hp": "phone",
        "nomor_hp": "phone",
        "telepon": "phone",
        "tanggal_lahir": "dob",
        "kota": "city",
        "provinsi": "state",
        "negara": "country",
        "alamat": "address",
    })
    normalized = str.maketrans({" ": "_", "-": "_"})
    mapping = {}
    for column in columns:
        key = str(column).strip().lower().translate(normalized)
        target = aliases.get(key) or aliases.get(key.replace("_", ""))
        if target and target not in mapping.values():
            mapping[str(column)] = target
    return mapping


def prepare_upload_frame(frame, mapping=None):
    rename = {}
    if mapping:
        for source, target in mapping.items():
            if source in frame.columns and target:
                rename[source] = target
    else:
        from src.config import COLUMN_MAP, DB_COLUMN_MAP

        normalized = {str(c).strip().lower().replace(" ", "_"): c for c in frame.columns}
        targets = set()
        for alias, target in DB_COLUMN_MAP.items():
            key = alias.strip().lower().replace(" ", "_")
            if key in normalized and target not in targets:
                rename[normalized[key]] = target
                targets.add(target)
        for canonical, source in COLUMN_MAP.items():
            for candidate in (canonical, source):
                key = candidate.strip().lower().replace(" ", "_")
                if key in normalized and canonical not in targets:
                    rename[normalized[key]] = canonical
                    targets.add(canonical)
                    break
    out = frame.rename(columns=rename).copy()
    if "record_id" not in out.columns:
        out.insert(0, "record_id", [f"rec_{i:06d}" for i in range(1, len(out) + 1)])
    return out


def entity_rows_from_predictions(predictions: pd.DataFrame, run_id: str):
    required = {"record_id_l", "record_id_r", "decision"}
    if not required.issubset(predictions.columns):
        raise ValueError("Prediction is missing required entity columns")

    parent = {}

    def find(record_id):
        parent.setdefault(record_id, record_id)
        while parent[record_id] != record_id:
            parent[record_id] = parent[parent[record_id]]
            record_id = parent[record_id]
        return record_id

    def union(left, right):
        left_root, right_root = find(left), find(right)
        if left_root != right_root:
            parent[right_root] = left_root

    matches = predictions[predictions["decision"].astype(str).str.upper() == "MATCH"]
    for left, right in matches[["record_id_l", "record_id_r"]].itertuples(index=False):
        left, right = str(left).strip(), str(right).strip()
        if left and right and left != right:
            union(left, right)

    components = {}
    for record_id in parent:
        components.setdefault(find(record_id), set()).add(record_id)

    entities, memberships = [], []
    for records in components.values():
        records = sorted(records)
        entity_id = str(uuid.uuid5(uuid.NAMESPACE_URL, f"{run_id}:{'|'.join(records)}"))
        entities.append((entity_id, records[0], "ACTIVE", run_id))
        memberships.extend((entity_id, record_id, "predictions", run_id) for record_id in records)
    return entities, memberships


def sync_entity_map_to_supabase(predictions: pd.DataFrame, run_id: str):
    """Simpan entity hasil run tanpa mengubah run lain."""
    from api.db import get_supabase_connection
    from psycopg2.extras import execute_values

    entities, memberships = entity_rows_from_predictions(predictions, run_id)
    with get_supabase_connection() as conn:
        with conn:
            with conn.cursor() as cur:
                cur.execute("DELETE FROM public.entity_membership WHERE run_id = %s", (run_id,))
                cur.execute("DELETE FROM public.entity_map WHERE run_id = %s", (run_id,))
                if entities:
                    execute_values(
                        cur,
                        """INSERT INTO public.entity_map
                           (entity_id, master_record_id, entity_status, run_id)
                           VALUES %s""",
                        entities,
                    )
                if memberships:
                    execute_values(
                        cur,
                        """INSERT INTO public.entity_membership
                           (entity_id, record_id, membership_source, run_id)
                           VALUES %s""",
                        memberships,
                    )
    return {"entities": len(entities), "memberships": len(memberships)}


def build_entity_map_from_run(run_id: str):
    from api.db import get_supabase_connection

    with get_supabase_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """SELECT record_id_l, record_id_r, decision
                   FROM public.predictions WHERE run_id = %s""",
                (run_id,),
            )
            predictions = pd.DataFrame(cur.fetchall(), columns=["record_id_l", "record_id_r", "decision"])
    if predictions.empty:
        return None
    return sync_entity_map_to_supabase(predictions, run_id)


def _get_redis_client():
    global _redis_client
    if not REDIS_URL:
        return None
    if _redis_client is None:
        try:
            import redis
            _redis_client = redis.from_url(REDIS_URL, socket_timeout=2, socket_connect_timeout=2)
        except Exception:
            return None
    try:
        _redis_client.ping()
        return _redis_client
    except Exception:
        return None


def _get_default_run_id() -> str | None:
    try:
        job = _latest_completed_job()
        run_id = _job_run_id(job)
        if run_id:
            return run_id
    except Exception:
        pass

    try:
        from api.db import get_supabase_connection

        with get_supabase_connection() as conn:
            with conn.cursor() as cur:
                try:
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
                    if row and row[0]:
                        return str(row[0])
                except Exception:
                    conn.rollback()
    except Exception:
        pass
    return None


_LAST_RUN_CACHE = {"key": None, "mtime_ns": None, "df": None}
_LAST_JOB_CACHE = {"mtime_ns": None, "job": None}
_REVIEWED_KEYS_CACHE = {"mtime_ns": None, "keys": None}


_API_RESPONSE_CACHE = {}
_API_RESPONSE_CACHE_LOCK = threading.Lock()
_API_CACHE_TTL = int(os.environ.get("NEXUS_API_CACHE_TTL", "45"))


def _api_cache_get(key):
    now = time.monotonic()
    with _API_RESPONSE_CACHE_LOCK:
        item = _API_RESPONSE_CACHE.get(key)
        if not item:
            return None
        if now > item["exp"]:
            _API_RESPONSE_CACHE.pop(key, None)
            return None
        return copy.deepcopy(item["value"])


def _api_cache_set(key, value, ttl=None):
    with _API_RESPONSE_CACHE_LOCK:
        _API_RESPONSE_CACHE[key] = {
            "exp": time.monotonic() + (ttl or _API_CACHE_TTL),
            "value": copy.deepcopy(value),
        }


def invalidate_api_cache(prefixes=None):
    with _API_RESPONSE_CACHE_LOCK:
        if not prefixes:
            _API_RESPONSE_CACHE.clear()
            return
        for key in list(_API_RESPONSE_CACHE):
            if any(key.startswith(prefix) for prefix in prefixes):
                _API_RESPONSE_CACHE.pop(key, None)


def invalidate_predictions_cache():
    global _predictions_df, _predictions_mtime, _predictions_source, _predictions_db_failed_at
    _predictions_df = None
    _predictions_mtime = None
    _predictions_source = None
    _predictions_db_failed_at = 0.0
    _LAST_RUN_CACHE["key"] = None
    _LAST_RUN_CACHE["mtime_ns"] = None
    _LAST_RUN_CACHE["df"] = None
    _LAST_JOB_CACHE["mtime_ns"] = None
    _LAST_JOB_CACHE["job"] = None
    _REVIEWED_KEYS_CACHE["mtime_ns"] = None
    _REVIEWED_KEYS_CACHE["keys"] = None
    invalidate_api_cache(("stats:", "predictions:", "entities:", "datasets:", "model:", "jobs:"))
    client = _get_redis_client()
    if client is not None:
        try:
            client.delete(PREDICTIONS_CACHE_KEY)
        except Exception:
            pass


def _load_predictions_from_supabase(run_id: str | None = None):
    from api.db import get_supabase_connection

    with get_supabase_connection() as conn:
        with conn.cursor() as cur:
            cur.execute("SET TRANSACTION READ ONLY")
            cur.execute("SET LOCAL statement_timeout = '60000'")
            if run_id:
                cur.execute(
                    """
                    SELECT record_id_l, record_id_r, match_probability, decision, model_version, run_id
                    FROM public.predictions
                    WHERE run_id = %s
                    """,
                    (run_id,),
                )
            else:
                cur.execute(
                    """
                    SELECT record_id_l, record_id_r, match_probability, decision, model_version, run_id
                    FROM public.predictions
                    """
                )
            columns = [column[0] for column in cur.description]
            rows = cur.fetchall()
    if not rows:
        return None
    frame = pd.DataFrame(rows, columns=columns)
    required = {"record_id_l", "record_id_r", "decision"}
    if not required.issubset(frame.columns):
        return None
    return frame


def _read_predictions_parquet():
    if not PREDICTIONS_PATH.exists():
        return None
    return pd.read_parquet(PREDICTIONS_PATH)


def _fetch_predictions_page(decision=None, q=None, page=1, per_page=50, exclude_reviewed=False, run_id: str = None):
    """
    Query satu halaman langsung ke Postgres agar antrean tidak memuat 700k+ row.
    Return None jika tabel/kolom tidak tersedia.
    """
    from api.db import get_supabase_connection

    run_id = run_id or _get_default_run_id()
    where = ["1=1"]
    params = []
    if decision:
        where.append("p.decision = %s")
        params.append(decision)
    if q:
        where.append("(p.record_id_l ILIKE %s OR p.record_id_r ILIKE %s)")
        params.extend([f"%{q}%", f"%{q}%"])
    if exclude_reviewed:
        where.append(
            """
            NOT EXISTS (
                SELECT 1 FROM public.nexus_review_decision_audit a
                WHERE a.decision IN ('MATCH', 'NON_MATCH')
                  AND (
                      (a.record_id_l = p.record_id_l AND a.record_id_r = p.record_id_r)
                      OR (a.record_id_l = p.record_id_r AND a.record_id_r = p.record_id_l)
                  )
            )
            """
        )
    if run_id:
        where.append("p.run_id = %s")
        params.append(run_id)
    where_sql = " AND ".join(where)
    offset = (page - 1) * per_page

    with get_supabase_connection() as conn:
        with conn.cursor() as cur:
            cur.execute("SET TRANSACTION READ ONLY")
            cur.execute("SET LOCAL statement_timeout = '30000'")
            cur.execute(f"SELECT COUNT(*) FROM public.predictions p WHERE {where_sql}", params)
            total = int(cur.fetchone()[0])
            cur.execute(
                f"""
                SELECT p.record_id_l, p.record_id_r, p.match_probability,
                       p.decision, p.model_version
                FROM public.predictions p
                WHERE {where_sql}
                ORDER BY p.record_id_l, p.record_id_r
                LIMIT %s OFFSET %s
                """,
                params + [per_page, offset],
            )
            columns = [column[0] for column in cur.description]
            rows = cur.fetchall()
    return {"rows": [dict(zip(columns, row)) for row in rows], "total": total, "run_id": run_id}


def get_predictions(run_id: str = None):
    """
    Data penuh untuk evaluasi/statistik.
    Default `PREDICTIONS_FULL_SOURCE=parquet` agar evaluasi 722k row cepat.
    Set `PREDICTIONS_FULL_SOURCE=supabase` untuk memaksa baca penuh dari Postgres.
    Antrean/API prediksi tetap memakai query paginasi ke Postgres.

    Parameters
    ----------
    run_id : str, optional
        If provided, only return predictions for this run ID.
        If None, returns the default run (newest from job registry).
    """
    global _predictions_df, _predictions_mtime, _predictions_source, _predictions_db_failed_at

    # --- Run ID filtering ---
    effective_run_id = run_id
    if effective_run_id is None:
        # Try to get default run from job registry
        effective_run_id = _get_default_run_id()

    # Cache proses (termasuk override manual dari test)
    if _predictions_df is not None and _predictions_source is None:
        # If run_id changed, clear cache
        if _predictions_source == "supabase" and _predictions_df is not None:
            # Check if current dataframe has the old run_id
            if "run_id" in _predictions_df.columns:
                if not (_predictions_df["run_id"] == effective_run_id).all():
                    # Run changed, reset
                    _predictions_df = None
                    _predictions_source = None
        return _predictions_df

    if PREDICTIONS_FULL_SOURCE != "supabase":
        frame = _read_predictions_parquet()
        if frame is not None and "run_id" in frame.columns:
            frame = frame[frame["run_id"] == effective_run_id]
        _predictions_df = frame
        _predictions_mtime = PREDICTIONS_PATH.stat().st_mtime_ns if frame is not None else None
        _predictions_source = "parquet" if frame is not None else None
        return frame

    # Cache Redis lintas proses
    client = _get_redis_client()
    if client is not None:
        try:
            cached = client.get(PREDICTIONS_CACHE_KEY)
            if cached:
                _predictions_df = pd.read_parquet(io.BytesIO(cached))
                _predictions_mtime = None
                _predictions_source = "redis"
                # Filter by run_id if needed
                if "run_id" in _predictions_df.columns:
                    _predictions_df = _predictions_df[_predictions_df["run_id"] == effective_run_id]
                return _predictions_df
        except Exception:
            pass

    if _predictions_df is not None and _predictions_source == "supabase":
        # Filter by run_id if needed
        if "run_id" in _predictions_df.columns:
            _predictions_df = _predictions_df[_predictions_df["run_id"] == effective_run_id]
        return _predictions_df

    now = datetime.now(timezone.utc).timestamp()
    if now - _predictions_db_failed_at > 30:
        try:
            frame = _load_predictions_from_supabase(effective_run_id)
            if frame is not None and not frame.empty:
                # fallback filter kalau run_id tidak dikirim/kolom beda
                if "run_id" in frame.columns and effective_run_id:
                    frame = frame[frame["run_id"] == effective_run_id]
                _predictions_df = frame
                _predictions_mtime = None
                _predictions_source = "supabase"
                if client is not None:
                    try:
                        buffer = io.BytesIO()
                        frame.to_parquet(buffer, index=False)
                        client.setex(PREDICTIONS_CACHE_KEY, PREDICTIONS_CACHE_TTL, buffer.getvalue())
                    except Exception:
                        pass
                return _predictions_df
        except Exception as exc:
            logger.warning("Supabase predictions unavailable, using parquet fallback: %s", exc)
            _predictions_db_failed_at = now

    frame = _read_predictions_parquet()
    _predictions_df = frame
    _predictions_mtime = PREDICTIONS_PATH.stat().st_mtime_ns if frame is not None else None
    _predictions_source = "parquet" if frame is not None else None
    return frame


def get_customers():
    global _customers_df, _customers_mtime

    if not PROCESSED_DATA_PATH.exists():
        _customers_df = None
        _customers_mtime = None
        return None
    mtime = PROCESSED_DATA_PATH.stat().st_mtime_ns
    if _customers_df is None or mtime != _customers_mtime:
        _customers_df = pd.read_parquet(PROCESSED_DATA_PATH)
        _customers_mtime = mtime
    return _customers_df



@app.get("/api/pair/{id1}/{id2}")
def pair_detail(id1: str, id2: str, request: Request):
    """Get prediction evidence and original customer records."""
    require_api_key(request)

    predictions = _load_last_run_predictions()
    if predictions is None:
        predictions = get_predictions()
    customers = get_customers()

    if predictions is None:
        raise HTTPException(
            status_code=404,
            detail="Prediction data not found"
        )

    if customers is None:
        raise HTTPException(
            status_code=404,
            detail="Processed customer data not found"
        )

    # Find the exact pair, regardless of pair orientation.
    mask = (
        (
            (predictions["record_id_l"] == id1) &
            (predictions["record_id_r"] == id2)
        ) |
        (
            (predictions["record_id_l"] == id2) &
            (predictions["record_id_r"] == id1)
        )
    )

    pair_rows = predictions[mask]

    if pair_rows.empty:
        # Fallback ke prediksi penuh bila pasangan tidak ada di run terakhir.
        fallback = get_predictions()
        if fallback is not None:
            fallback_mask = (
                (
                    (fallback["record_id_l"] == id1) &
                    (fallback["record_id_r"] == id2)
                ) |
                (
                    (fallback["record_id_l"] == id2) &
                    (fallback["record_id_r"] == id1)
                )
            )
            fallback_rows = fallback[fallback_mask]
            if not fallback_rows.empty:
                predictions = fallback
                pair_rows = fallback_rows

    if pair_rows.empty:
        raise HTTPException(
            status_code=404,
            detail="Pair not found"
        )

    if len(pair_rows) > 1:
        raise HTTPException(
            status_code=409,
            detail="Multiple prediction rows found for this pair"
        )

    pair = pair_rows.iloc[0]

    # Lookup both customer records.
    customer_index = customers.set_index("record_id", drop=False)

    missing = [rid for rid in (id1, id2) if rid not in customer_index.index]
    if missing:
        logger.warning("Pair detail: record tidak ada di data pelanggan lokal: %s", missing)

    record_a = customer_index.loc[id1] if id1 in customer_index.index else pd.Series({"record_id": id1})
    record_b = customer_index.loc[id2] if id2 in customer_index.index else pd.Series({"record_id": id2})

    # Convert pandas/numpy values into JSON-safe Python values.
    def clean_value(value):
        if pd.isna(value):
            return None

        if isinstance(value, np.generic):
            return value.item()

        if isinstance(value, pd.Timestamp):
            return value.isoformat()

        return value

    customer_fields = [
        "record_id",
        "customer_id",
        "first_name",
        "last_name",
        "email",
        "phone_number",
        "gender",
        "dob",
        "address",
        "city",
        "state",
        "country",
    ]

    evidence_fields = [
        "match_weight",
        "match_probability",
        "gamma_name",
        "gamma_contact",
        "gamma_location",
        "gamma_dob",
        "match_key",
        "business_rule",
        "first_name_std_l",
        "first_name_std_r",
        "last_name_std_l",
        "last_name_std_r",
        "email_std_l",
        "email_std_r",
        "phone_std_l",
        "phone_std_r",
        "city_std_l",
        "city_std_r",
        "address_std_l",
        "address_std_r",
        "state_std_l",
        "state_std_r",
        "dob_std_l",
        "dob_std_r",
    ]

    def serialize_record(row):
        return {
            field: clean_value(row[field])
            for field in customer_fields
            if field in row.index
        }

    evidence = {
        field: clean_value(pair[field])
        for field in evidence_fields
        if field in pair.index
    }

    return JSONResponse({
        "record_id_l": str(pair["record_id_l"]),
        "record_id_r": str(pair["record_id_r"]),
        "match_probability": clean_value(pair["match_probability"]),
        "decision": str(pair["decision"]),
        "record_a": serialize_record(record_a),
        "record_b": serialize_record(record_b),
        "evidence": evidence,
    })



def _update_prediction_decision_in_supabase(record_id_l, record_id_r, decision):
    """Sinkronkan keputusan review ke tabel predictions di Supabase (best effort)."""
    try:
        from api.db import get_supabase_connection

        with get_supabase_connection() as conn:
            with conn:
                with conn.cursor() as cur:
                    cur.execute(
                        """
                        UPDATE public.predictions
                        SET decision = %s, updated_at = NOW()
                        WHERE (record_id_l = %s AND record_id_r = %s)
                           OR (record_id_l = %s AND record_id_r = %s)
                        """,
                        (decision, record_id_l, record_id_r, record_id_r, record_id_l),
                    )
        invalidate_predictions_cache()
    except Exception as exc:
        logger.warning("Could not sync review decision to Supabase predictions: %s", exc)


@app.post("/api/pair/{id1}/{id2}/decision")
def pair_decision(
    id1: str,
    id2: str,
    data: dict,
    request: Request,
    scope: str = "full",
):
    """Persist a human review decision for a prediction pair."""
    authenticated_user = require_api_key(request)

    decision = str(data.get("decision", "")).upper()
    if decision not in {"MATCH", "NON_MATCH", "REVIEW"}:
        raise HTTPException(status_code=422, detail="decision must be MATCH, NON_MATCH, or REVIEW")
    if scope not in {"sample", "full"}:
        raise HTTPException(status_code=422, detail="scope must be sample or full")
    reviewer = authenticated_user["id"]
    reason = str(data.get("reason", "")).strip()
    if decision != "REVIEW" and not reason:
        raise HTTPException(status_code=422, detail="reason is required for MATCH or NON_MATCH")
    request_id = str(data.get("request_id") or uuid.uuid4())

    df = get_predictions()
    if df is None:
        raise HTTPException(status_code=404, detail="Prediction data not found")

    mask = (
        (
            (df["record_id_l"].astype(str) == id1)
            & (df["record_id_r"].astype(str) == id2)
        )
        | (
            (df["record_id_l"].astype(str) == id2)
            & (df["record_id_r"].astype(str) == id1)
        )
    )
    if not mask.any():
        raise HTTPException(status_code=404, detail="Pair not found")
    if int(mask.sum()) > 1:
        raise HTTPException(status_code=409, detail="Multiple prediction rows found for this pair")

    record = df.loc[mask].iloc[0]
    pair_probability = clean_pair_probability(record["match_probability"])
    audit = {
        "request_id": request_id,
        "record_id_l": str(record["record_id_l"]),
        "record_id_r": str(record["record_id_r"]),
        "decision": decision,
        "reviewer": reviewer,
        "reason": reason,
        "scope": scope,
        "match_probability": pair_probability,
        "model_version": read_model_version(),
        "created_at": datetime.now(timezone.utc).isoformat(),
    }
    audit_result = persist_review_decision_to_supabase(audit)

    # Keputusan final masuk audit lalu gold label terkurasi. REVIEW hanya audit.
    try:
        gold_label_result = _save_gold_label({
            **audit,
            "source": "review_ui",
            "split": data.get("split"),
        })
    except Exception as error:
        logger.warning("Gold label not saved: %s", error)
        gold_label_result = None

    # Keputusan manusia menggantikan keputusan model pada prediction aktif.
    # MATCH/NON_MATCH keluar dari queue; REVIEW tetap tertunda.
    global _predictions_df, _predictions_mtime, _predictions_source
    df.loc[mask, "decision"] = decision
    _predictions_df = df
    invalidate_api_cache(("stats:", "predictions:"))
    # Utama: sinkron ke Supabase. File lokal hanya cache opsional.
    _update_prediction_decision_in_supabase(
        audit["record_id_l"], audit["record_id_r"], decision
    )
    try:
        PREDICTIONS_PATH.parent.mkdir(parents=True, exist_ok=True)
        df.to_parquet(PREDICTIONS_PATH, index=False)
        _predictions_mtime = PREDICTIONS_PATH.stat().st_mtime_ns
    except Exception as exc:
        logger.warning("Local predictions cache not updated: %s", exc)
        _predictions_mtime = None

    _REVIEWED_KEYS_CACHE["mtime_ns"] = None
    _REVIEWED_KEYS_CACHE["keys"] = None
    return JSONResponse({
        "status": "saved" if audit_result["created"] else "duplicate",
        "record_id_l": audit["record_id_l"],
        "record_id_r": audit["record_id_r"],
        "decision": decision,
        "scope": scope,
        "request_id": request_id,
        "supabase_sync": {"synced": True, "pair_id": audit_result["pair_id"]},
        "gold_label": gold_label_result,
        "audit": audit_result["record"],
    })


@app.post("/api/reviews/bulk")
def bulk_pair_decisions(data: dict, request: Request):
    require_api_key(request)
    pair_ids = data.get("pair_ids") or []
    decision = str(data.get("decision", "")).upper()
    reason = str(data.get("reason", "")).strip()
    if not isinstance(pair_ids, list) or not pair_ids:
        raise HTTPException(status_code=422, detail="pair_ids must be a non-empty list")
    if len(pair_ids) > 100:
        raise HTTPException(status_code=422, detail="pair_ids cannot exceed 100")
    if decision not in {"MATCH", "NON_MATCH", "REVIEW"}:
        raise HTTPException(status_code=422, detail="decision must be MATCH, NON_MATCH, or REVIEW")
    if decision != "REVIEW" and not reason:
        raise HTTPException(status_code=422, detail="reason is required for MATCH or NON_MATCH")

    results = []
    base_request_id = str(data.get("request_id") or uuid.uuid4())
    for pair_id in pair_ids:
        left, separator, right = str(pair_id).partition("__")
        if not separator:
            results.append({"pair_id": pair_id, "status": "invalid"})
            continue
        try:
            pair_request_id = str(uuid.uuid5(
                uuid.NAMESPACE_URL,
                f"{base_request_id}:{pair_id}",
            ))
            result = pair_decision(left, right, {
                "decision": decision,
                "reviewer": "",
                "reason": reason,
                "request_id": pair_request_id,
            }, request, scope="full")
            payload = json.loads(result.body)
            results.append({"pair_id": pair_id, "status": payload["status"]})
        except HTTPException as exc:
            results.append({"pair_id": pair_id, "status": "error", "detail": exc.detail})
    _REVIEWED_KEYS_CACHE["mtime_ns"] = None
    _REVIEWED_KEYS_CACHE["keys"] = None
    return JSONResponse({"status": "completed", "total": len(results), "results": results})


@app.get("/api/reviews/history")
def review_history(request: Request, page: int = Query(1, ge=1), per_page: int = Query(50, ge=1, le=100)):
    require_api_key(request)
    start = (page - 1) * per_page
    total = query_review_audit(
        "SELECT COUNT(*) AS total FROM public.nexus_review_decision_audit"
    )[0]["total"]
    rows = query_review_audit(
        """
        SELECT request_id, pair_id, record_id_l, record_id_r, decision,
               reviewer, reason, scope, match_probability, model_version, created_at
        FROM public.nexus_review_decision_audit
        ORDER BY created_at DESC, audit_id DESC
        LIMIT %s OFFSET %s
        """,
        (per_page, start),
    )
    return JSONResponse({
        "items": rows,
        "total": total,
        "page": page,
        "per_page": per_page,
    })


@app.get("/api/reviews/summary")
def review_summary(request: Request):
    require_api_key(request)
    utc_today = datetime.now(timezone.utc).replace(
        hour=0,
        minute=0,
        second=0,
        microsecond=0,
    )
    summary = query_review_audit(
        """
        SELECT COUNT(*) AS total_decisions,
               COUNT(*) FILTER (WHERE created_at >= %s) AS reviewed_today,
               COUNT(*) FILTER (WHERE decision = 'MATCH') AS matches,
               COUNT(*) FILTER (
                   WHERE decision IN ('MATCH', 'NON_MATCH')
               ) AS substantive_decisions,
               MAX(created_at) AS last_reviewed_at
        FROM public.nexus_review_decision_audit
        """,
        (utc_today,),
    )[0]
    substantive = summary["substantive_decisions"]
    agreement_rate = (
        summary["matches"] / substantive
        if substantive
        else None
    )
    return JSONResponse({
        "reviewed_today": summary["reviewed_today"],
        "agreement_rate": agreement_rate,
        "total_decisions": summary["total_decisions"],
        "last_reviewed_at": summary["last_reviewed_at"],
    })


@app.get("/api/settings/workspace")
def get_workspace_settings(request: Request):
    require_api_key(request)
    return JSONResponse({"settings": read_workspace_settings()})


@app.put("/api/settings/workspace")
def update_workspace_settings(data: dict, request: Request):
    require_api_key(request)
    unknown_fields = set(data) - WORKSPACE_SETTINGS_FIELDS
    if unknown_fields:
        raise HTTPException(status_code=422, detail="Unsupported workspace settings field")

    settings = {**read_workspace_settings(), **data}
    for field in ("workspace_name", "timezone"):
        value = settings[field]
        if not isinstance(value, str) or not value.strip() or len(value) > 100:
            raise HTTPException(status_code=422, detail=f"{field} must be a non-empty string of at most 100 characters")
        settings[field] = value.strip()
    if not isinstance(settings["default_landing_page"], str) or settings["default_landing_page"] not in {"dashboard", "processing", "review"}:
        raise HTTPException(status_code=422, detail="default_landing_page is invalid")
    if not isinstance(settings["date_format"], str) or settings["date_format"] not in {"DD MMM YYYY", "YYYY-MM-DD", "MM/DD/YYYY"}:
        raise HTTPException(status_code=422, detail="date_format is invalid")
    if not isinstance(settings["theme"], str) or settings["theme"] not in {"light", "dark"}:
        raise HTTPException(status_code=422, detail="theme is invalid")
    destination_ids = {item["id"] for item in read_output_destinations()}
    if settings["default_output_destination"] not in destination_ids:
        raise HTTPException(status_code=422, detail="default_output_destination is not registered")
    for field in (
        "preserve_source_data",
        "require_output_confirmation",
        "keep_processing_audit_trail",
    ):
        if type(settings[field]) is not bool:
            raise HTTPException(status_code=422, detail=f"{field} must be a boolean")

    write_workspace_settings(settings)
    return JSONResponse({"settings": settings})


@app.get("/api/activity/trend")
def activity_trend(request: Request, days: int = Query(30, ge=1, le=365), interval: str = "day"):
    require_api_key(request)
    if interval not in {"hour", "day"}:
        raise HTTPException(status_code=422, detail="interval must be hour or day")

    now = datetime.now(timezone.utc)
    if interval == "hour":
        end = now.replace(minute=0, second=0, microsecond=0)
        buckets = [(end - timedelta(hours=offset)).strftime("%Y-%m-%dT%H:00:00Z")
                   for offset in range(days * 24 - 1, -1, -1)]
    else:
        buckets = [(now.date() - timedelta(days=offset)).isoformat()
                   for offset in range(days - 1, -1, -1)]

    by_bucket = {
        key: {"bucket": key, "date": key[:10], "processed": 0, "runs": 0, "reviews": 0}
        for key in buckets
    }

    def bucket_of(value):
        raw = str(value or "").strip()
        if not raw:
            return None
        try:
            parsed = datetime.fromisoformat(raw.replace("Z", "+00:00"))
        except ValueError:
            prefix = raw[:13].replace(" ", "T") if interval == "hour" else raw[:10]
            if interval == "hour" and len(prefix) == 13:
                return f"{prefix}:00:00Z"
            return prefix if len(prefix) == 10 else None
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
        parsed = parsed.astimezone(timezone.utc)
        return parsed.strftime("%Y-%m-%dT%H:00:00Z" if interval == "hour" else "%Y-%m-%d")

    def add_count(bucket, field, value):
        if bucket not in by_bucket:
            return
        try:
            by_bucket[bucket][field] += int(value or 0)
        except (TypeError, ValueError):
            pass

    history_path = OUTPUT_DIR / "incremental_history.jsonl"
    if history_path.exists():
        for line in history_path.read_text(encoding="utf-8").splitlines():
            if not line.strip():
                continue
            try:
                entry = json.loads(line)
            except json.JSONDecodeError:
                continue
            bucket = bucket_of(entry.get("timestamp"))
            add_count(bucket, "processed", entry.get("rows", entry.get("processed_records")))
            add_count(bucket, "runs", 1)

    for job in read_job_registry()["jobs"]:
        bucket = bucket_of(job.get("created_at"))
        add_count(bucket, "processed", job.get("records_count"))
        add_count(bucket, "runs", 1)

    if interval == "hour":
        earliest_bucket = datetime.fromisoformat(buckets[0].replace("Z", "+00:00"))
    else:
        earliest_bucket = datetime.fromisoformat(buckets[0]).replace(tzinfo=timezone.utc)
    for row in query_review_audit(
        """
        SELECT created_at
        FROM public.nexus_review_decision_audit
        WHERE created_at >= %s
        """,
        (earliest_bucket,),
    ):
        add_count(bucket_of(row.get("created_at")), "reviews", 1)

    trend = [by_bucket[key] for key in buckets]
    total = sum(point["processed"] for point in trend)
    return JSONResponse({
        "trend": trend,
        "days": days,
        "interval": interval,
        "total_processed": total,
        "average_per_interval": round(total / len(trend), 1) if trend else 0,
    })


@app.get("/api/output/destinations")
def list_output_destinations(request: Request):
    require_api_key(request)
    destinations = read_output_destinations()
    return JSONResponse({"destinations": destinations, "total": len(destinations)})


@app.post("/api/output/destinations")
def create_output_destination(data: dict, request: Request):
    require_api_key(request)
    name = str(data.get("name") or "").strip()
    kind = data.get("type")
    config = data.get("config")
    if not name or len(name) > 100:
        raise HTTPException(status_code=422, detail="name must be a non-empty string of at most 100 characters")
    if kind not in OUTPUT_DESTINATION_TYPES:
        raise HTTPException(status_code=422, detail="Only Supabase output destinations are supported")
    if not isinstance(config, dict):
        raise HTTPException(status_code=422, detail="config must be an object")
    if config != {"table": "public.dedup_outputs"}:
        raise HTTPException(
            status_code=422,
            detail="Supabase output must target public.dedup_outputs",
        )
    if "enabled" in data and type(data["enabled"]) is not bool:
        raise HTTPException(status_code=422, detail="enabled must be a boolean")

    destinations = read_output_destinations()
    if any(item["id"].casefold() == name.casefold() for item in destinations):
        raise HTTPException(status_code=409, detail="Output destination already exists")
    entry = {
        "id": name,
        "type": kind,
        "name": name,
        "config": config,
        "enabled": data.get("enabled", True) is not False,
        "builtin": False,
    }
    destinations.append(entry)
    write_output_destinations(destinations[len(DEFAULT_OUTPUT_DESTINATIONS):])
    return JSONResponse({"destination": entry}, status_code=201)


@app.delete("/api/output/destinations/{destination_id}")
def delete_output_destination(destination_id: str, request: Request):
    require_api_key(request)
    destinations = read_output_destinations()
    entry = next((item for item in destinations if item["id"] == destination_id), None)
    if entry is None:
        raise HTTPException(status_code=404, detail="Output destination not found")
    if entry.get("builtin"):
        raise HTTPException(status_code=409, detail="Built-in output destinations cannot be deleted")
    destinations.remove(entry)
    write_output_destinations(destinations[len(DEFAULT_OUTPUT_DESTINATIONS):])
    return JSONResponse({"deleted": destination_id})


@app.get("/api/engines")
def list_engines(request: Request):
    require_api_key(request)
    return JSONResponse({
        "engines": list(SUPPORTED_ENGINES.values()),
        "total": len(SUPPORTED_ENGINES),
    })


def resolve_job_configuration(data):
    engine_id = data.get("engine_id", "splink_duckdb")
    if not isinstance(engine_id, str) or engine_id not in SUPPORTED_ENGINES:
        raise HTTPException(status_code=422, detail="engine_id is not registered")
    destination_id = data.get("output_destination_id")
    if destination_id is None:
        destination_id = read_workspace_settings()["default_output_destination"]
    if not isinstance(destination_id, str):
        raise HTTPException(status_code=422, detail="output_destination_id must be a string")
    destination = next(
        (item for item in read_output_destinations() if item.get("id") == destination_id),
        None,
    )
    if destination is None:
        raise HTTPException(status_code=422, detail="output_destination_id is not registered")
    if destination.get("enabled") is not True:
        raise HTTPException(status_code=409, detail="Output destination is disabled")
    if destination.get("type") == "supabase" and destination.get("config") != {
        "table": "public.dedup_outputs",
    }:
        raise HTTPException(status_code=422, detail="Supabase output destination has an unsupported table")
    if destination.get("type") not in {"local", "supabase"}:
        raise HTTPException(status_code=422, detail="Output destination type is not supported")
    return SUPPORTED_ENGINES[engine_id], destination


@app.get("/api/database/connections")
def list_database_connections(request: Request):
    require_api_key(request)
    connections = read_connection_profiles()
    return JSONResponse({
        "connections": [public_connection_profile(item) for item in connections],
        "total": len(connections),
    })


@app.post("/api/database/connections")
def create_database_connection(data: dict, request: Request):
    require_api_key(request)
    values = validate_connection_profile(data)
    encrypted_password = connection_encryption().encrypt(
        values.pop("password").encode("utf-8")
    ).decode("ascii")
    with CONNECTION_PROFILES_LOCK:
        connections = read_connection_profiles()
        if any(
            item.get("name", "").casefold() == values["name"].casefold()
            for item in connections
        ):
            raise HTTPException(status_code=409, detail="Connection name already exists")
        profile = {
            "id": str(uuid.uuid4()),
            **values,
            "encrypted_password": encrypted_password,
        }
        connections.append(profile)
        write_connection_profiles(connections)
    return JSONResponse(
        {"connection": public_connection_profile(profile)},
        status_code=201,
    )


@app.delete("/api/database/connections/{connection_id}")
def delete_database_connection(connection_id: str, request: Request):
    require_api_key(request)
    with CONNECTION_PROFILES_LOCK:
        connections = read_connection_profiles()
        profile = next(
            (item for item in connections if item.get("id") == connection_id),
            None,
        )
        if profile is None:
            raise HTTPException(status_code=404, detail="Database connection not found")
        connections.remove(profile)
        write_connection_profiles(connections)
    return JSONResponse({"deleted": connection_id})


@app.post("/api/database/connections/{connection_id}/test")
def test_database_connection(connection_id: str, request: Request):
    require_api_key(request)
    profile = next(
        (
            item for item in read_connection_profiles()
            if item.get("id") == connection_id
        ),
        None,
    )
    if profile is None:
        raise HTTPException(status_code=404, detail="Database connection not found")

    from cryptography.fernet import InvalidToken

    try:
        password = connection_encryption().decrypt(
            profile["encrypted_password"].encode("ascii")
        ).decode("utf-8")
    except (InvalidToken, KeyError, UnicodeDecodeError) as exc:
        raise HTTPException(
            status_code=503,
            detail="Stored database credentials cannot be decrypted",
        ) from exc

    import psycopg2

    try:
        connection = psycopg2.connect(
            host=profile["host"],
            port=profile["port"],
            dbname=profile["database"],
            user=profile["username"],
            password=password,
            connect_timeout=5,
            sslmode=(
                "prefer"
                if profile["host"] == "localhost"
                or (
                    _is_loopback_database_host(profile["host"])
                )
                else "require"
            ),
        )
        try:
            with connection.cursor() as cursor:
                cursor.execute("SELECT 1")
                if cursor.fetchone() != (1,):
                    raise HTTPException(
                        status_code=502,
                        detail="Database connection test returned an unexpected result",
                    )
        finally:
            connection.close()
    except psycopg2.Error as exc:
        raise HTTPException(
            status_code=502,
            detail="Database connection test failed",
        ) from exc

    return JSONResponse({"id": connection_id, "status": "connected"})


def _is_loopback_database_host(host):
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


@app.get("/api/datasets")
def list_datasets(request: Request):
    require_api_key(request)
    registry = read_dataset_registry()
    datasets = registry.get("datasets", [])
    return JSONResponse({"datasets": datasets, "total": len(datasets)})


def _get_dataset_or_404(dataset_id: str):
    registry = read_dataset_registry()
    for dataset in registry.get("datasets", []):
        if dataset.get("id") == dataset_id:
            return dataset, registry
    raise HTTPException(status_code=404, detail="Dataset not found")


@app.get("/api/datasets/{dataset_id}")
def get_dataset(dataset_id: str, request: Request):
    require_api_key(request)
    dataset, _ = _get_dataset_or_404(dataset_id)
    return JSONResponse({"dataset": dataset})


@app.get("/api/datasets/{dataset_id}/schema")
def get_dataset_schema(dataset_id: str, request: Request):
    require_api_key(request)
    dataset, _ = _get_dataset_or_404(dataset_id)
    file_path = DATASET_UPLOAD_DIR / dataset.get("filename", f"{dataset_id}.csv")
    if not file_path.exists():
        raise HTTPException(status_code=404, detail="Dataset file not found")
    suffix = file_path.suffix.lower()
    frame = pd.read_parquet(file_path) if suffix == ".parquet" else pd.read_csv(file_path)
    report = build_dataset_schema_report(
        frame,
        mapping=dataset.get("column_mapping") or {},
        source_columns=dataset.get("source_columns") or [str(c) for c in frame.columns],
    )
    return JSONResponse({"dataset_id": dataset_id, "schema_report": report, "dataset": dataset})


@app.post("/api/datasets/{dataset_id}/remap")
async def remap_dataset(dataset_id: str, request: Request):
    require_api_key(request)
    body = await request.json()
    mapping = body.get("column_mapping")
    if mapping is None or not isinstance(mapping, dict):
        raise HTTPException(status_code=422, detail="column_mapping must be an object")

    dataset, registry = _get_dataset_or_404(dataset_id)
    source_name = dataset.get("source_filename") or dataset.get("filename")
    if not source_name:
        raise HTTPException(status_code=404, detail="Dataset source file not found")
    source_path = DATASET_UPLOAD_DIR / source_name
    if not source_path.exists():
        # fallback ke file kerja lama
        source_path = DATASET_UPLOAD_DIR / dataset.get("filename", f"{dataset_id}.csv")
    if not source_path.exists():
        raise HTTPException(status_code=404, detail="Dataset source file not found")

    suffix = source_path.suffix.lower()
    frame = pd.read_parquet(source_path) if suffix == ".parquet" else pd.read_csv(source_path)
    source_columns = [str(c) for c in frame.columns]
    validate_column_mapping(mapping, frame.columns)
    mapped = prepare_upload_frame(frame, mapping)
    mapped = validate_dataset_frame(mapped)
    schema_report = build_dataset_schema_report(mapped, mapping=mapping, source_columns=source_columns)

    # simpan hasil remap sebagai file kerja
    work_name = dataset.get("filename") or f"{dataset_id}{suffix}"
    work_path = DATASET_UPLOAD_DIR / work_name
    suffix_work = Path(work_name).suffix.lower() or suffix
    if suffix_work == ".parquet":
        mapped.to_parquet(work_path, index=False)
    else:
        mapped.to_csv(work_path, index=False)

    updated = {
        **dataset,
        "rows": len(mapped),
        "columns": len(mapped.columns),
        "status": "Validated",
        "schema_status": schema_report["status"],
        "schema_status_label": schema_report["status_label"],
        "column_mapping": {str(k): str(v) for k, v in mapping.items()},
        "source_columns": source_columns,
        "schema_report": schema_report,
        "updated": datetime.now(timezone.utc).isoformat(),
    }
    datasets = registry.get("datasets", [])
    for i, item in enumerate(datasets):
        if item.get("id") == dataset_id:
            datasets[i] = updated
            break
    registry["datasets"] = datasets
    DATASET_REGISTRY_PATH.parent.mkdir(parents=True, exist_ok=True)
    tmp = DATASET_REGISTRY_PATH.with_suffix(".tmp.json")
    import json
    tmp.write_text(json.dumps(registry, indent=2), encoding="utf-8")
    os.replace(tmp, DATASET_REGISTRY_PATH)
    return JSONResponse({"status": "remapped", "dataset": updated, "schema_report": schema_report})


SUPABASE_TABLES = [
    "customers",
    "dedup_outputs",
    "review_queue_records",
    "entity_map",
    "entity_membership",
    "entity_conflict",
    "master_customer_current",
    "processed_customers",
]


@app.get("/api/supabase/status")
def supabase_status(request: Request):
    require_api_key(request)

    try:
        from api.db import get_supabase_connection

        with get_supabase_connection() as conn:
            with conn.cursor() as cursor:
                cursor.execute("""
                    SELECT current_database(), current_schema()
                """)
                database, schema = cursor.fetchone()

                cursor.execute("""
                    SELECT COUNT(*)
                    FROM information_schema.tables
                    WHERE table_schema = 'public'
                """)
                table_count = cursor.fetchone()[0]

        return JSONResponse({
            "status": "connected",
            "database": database,
            "schema": schema,
            "table_count": table_count,
        })

    except Exception as exc:
        return JSONResponse({
            "status": "unavailable",
            "schema": "public",
            "error": type(exc).__name__,
        }, status_code=503)


@app.get("/api/supabase/tables")
def supabase_tables(request: Request):
    require_api_key(request)
    cache_key = "datasets:tables"
    cached = _api_cache_get(cache_key)
    if cached is not None:
        return JSONResponse(cached)

    try:
        from api.db import get_supabase_connection

        with get_supabase_connection() as conn:
            with conn.cursor() as cursor:
                cursor.execute("""
                    SELECT table_name
                    FROM information_schema.tables
                    WHERE table_schema = 'public'
                    ORDER BY table_name
                """)

                tables = [row[0] for row in cursor.fetchall()]

        payload = {"tables": tables, "total": len(tables)}
        _api_cache_set(cache_key, payload, ttl=60)
        return JSONResponse(payload)

    except Exception as exc:
        raise HTTPException(
            status_code=503,
            detail=f"Supabase unavailable: {type(exc).__name__}"
        )


@app.get("/api/supabase/datasets")
def supabase_datasets(request: Request):
    require_api_key(request)
    cache_key = "datasets:supabase"
    cached = _api_cache_get(cache_key)
    if cached is not None:
        return JSONResponse(cached)

    try:
        from api.db import get_supabase_connection
        from psycopg2 import sql

        datasets = []

        with get_supabase_connection() as conn:
            with conn.cursor() as cursor:
                # Get all user-defined tables in the public schema
                cursor.execute(
                    """
                    SELECT table_name FROM information_schema.tables
                    WHERE table_schema = 'public'
                    AND table_type = 'BASE TABLE'
                    AND table_name NOT IN (
                        SELECT table_name FROM information_schema.tables
                        WHERE table_schema = 'auth'
                        UNION
                        SELECT table_name FROM information_schema.tables
                        WHERE table_schema = 'extensions'
                        UNION
                        SELECT table_name FROM information_schema.tables
                        WHERE table_schema = 'realtime'
                        UNION
                        SELECT table_name FROM information_schema.tables
                        WHERE table_schema = 'storage'
                        UNION
                        SELECT table_name FROM information_schema.tables
                        WHERE table_schema = 'supabase_migrations'
                        UNION
                        SELECT table_name FROM information_schema.tables
                        WHERE table_schema = 'vault'
                    )
                    ORDER BY table_name
                    """
                )
                user_tables = [row[0] for row in cursor.fetchall()]
                if not user_tables:
                    return JSONResponse({"datasets": [], "total": 0})

                with conn.cursor() as cursor:
                    cursor.execute(
                        """
                        SELECT relname, n_live_tup
                        FROM pg_stat_user_tables
                        WHERE schemaname = 'public' AND relname = ANY(%s)
                        """,
                        (user_tables,),
                    )
                    row_counts = {r[0]: int(r[1] or 0) for r in cursor.fetchall()}

                for table in user_tables:
                    datasets.append({
                        "name": table,
                        "source": "Supabase",
                        "rows": row_counts.get(table, 0),
                        "status": "Available",
                    })

        payload = {"datasets": datasets, "total": len(datasets)}
        _api_cache_set(cache_key, payload, ttl=60)
        return JSONResponse(payload)

    except Exception as exc:
        raise HTTPException(
            status_code=503,
            detail=f"Supabase unavailable: {type(exc).__name__}"
        )

@app.get("/api/supabase/tables/{table}/columns")
def supabase_table_columns(table: str, request: Request):
    require_api_key(request)
    if table not in SUPABASE_TABLES:
        raise HTTPException(status_code=404, detail="Table not found in Supabase allowlist")

    try:
        from api.db import get_supabase_connection
        with get_supabase_connection() as conn:
            with conn.cursor() as cursor:
                cursor.execute("SET TRANSACTION READ ONLY")
                cursor.execute(
                    """
                    SELECT column_name, data_type, is_nullable
                    FROM information_schema.columns
                    WHERE table_schema = 'public' AND table_name = %s
                    ORDER BY ordinal_position
                    """,
                    (table,),
                )
                rows = cursor.fetchall()

        if not rows:
            raise HTTPException(status_code=404, detail="Table not found in schema public")

        columns = [
            {"name": r[0], "type": r[1], "nullable": r[2] == "YES"}
            for r in rows
        ]
        return JSONResponse({
            "schema": "public",
            "table": table,
            "columns": columns,
            "total": len(columns),
        })

    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(
            status_code=503,
            detail=f"Supabase unavailable: {type(exc).__name__}"
        )


@app.get("/api/supabase/tables/{table}/preview")
def supabase_table_preview(
    table: str,
    request: Request,
    limit: int = Query(25, ge=1, le=100),
):
    require_api_key(request)
    if table not in SUPABASE_TABLES:
        raise HTTPException(status_code=404, detail="Table not found in Supabase allowlist")

    try:
        from api.db import get_supabase_connection
        from psycopg2 import sql
        import decimal

        with get_supabase_connection() as conn:
            with conn.cursor() as cursor:
                cursor.execute("SET TRANSACTION READ ONLY")
                query = sql.SQL("SELECT * FROM {}.{} LIMIT %s").format(
                    sql.Identifier("public"),
                    sql.Identifier(table),
                )
                cursor.execute(query, (limit,))
                col_names = [desc[0] for desc in cursor.description] if cursor.description else []
                raw_rows = cursor.fetchall()

        # Konversi tipe data agar JSON-safe
        def serialize_val(val):
            if val is None:
                return None
            if isinstance(val, (datetime, pd.Timestamp)):
                return val.isoformat()
            if hasattr(val, "isoformat"):
                return val.isoformat()
            if isinstance(val, decimal.Decimal):
                return float(val) if (val % 1) else int(val)
            if isinstance(val, (np.generic,)):
                return val.item()
            if isinstance(val, bytes):
                return val.decode("utf-8", errors="replace")
            return val

        records = [
            {col: serialize_val(val) for col, val in zip(col_names, row)}
            for row in raw_rows
        ]

        return JSONResponse({
            "schema": "public",
            "table": table,
            "columns": col_names,
            "rows": records,
            "total_previewed": len(records),
            "limit": limit,
        })

    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(
            status_code=503,
            detail=f"Supabase preview failed: {type(exc).__name__}"
        )


@app.post("/api/supabase/ingest")
def supabase_ingest(data: dict, request: Request):
    require_api_key(request)
    table = str(data.get("table", "")).strip()
    limit = data.get("limit", 5000)
    if not table:
        raise HTTPException(status_code=422, detail="table is required")
    if isinstance(limit, bool) or not isinstance(limit, int) or limit < 1 or limit > 50000:
        raise HTTPException(status_code=422, detail="limit must be between 1 and 50000")

    # Tabel boleh berperan sebagai input maupun output. Validasi schema tetap wajib.
    allowed_ingest_tables = set(SUPABASE_TABLES)
    if table not in allowed_ingest_tables:
        raise HTTPException(
            status_code=422,
            detail=f"Table is not allowlisted for ingest. Allowed: {sorted(allowed_ingest_tables)}"
        )

    try:
        from api.db import get_supabase_connection
        from psycopg2 import sql

        with get_supabase_connection() as conn:
            with conn.cursor() as cursor:
                cursor.execute("SET TRANSACTION READ ONLY")
                query = sql.SQL("SELECT * FROM {}.{} LIMIT %s").format(
                    sql.Identifier("public"),
                    sql.Identifier(table),
                )
                cursor.execute(query, (limit,))
                columns = [
                    description.name if hasattr(description, "name") else description[0]
                    for description in cursor.description
                ]
                rows = cursor.fetchall()
        frame = pd.DataFrame(rows, columns=columns)
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(status_code=503, detail=f"Supabase ingest failed: {type(exc).__name__}")

    if frame.empty:
        return JSONResponse({"status": "empty", "table": table, "rows": 0})

    validate_dataset_frame(frame)

    DATASET_UPLOAD_DIR.mkdir(parents=True, exist_ok=True)
    dataset_id = f"SB-{uuid.uuid4().hex[:8].upper()}"
    target = DATASET_UPLOAD_DIR / f"{dataset_id}.csv"
    tmp_target = target.with_suffix(".tmp")
    dataset = {
        "id": dataset_id,
        "name": f"{table} (Supabase)",
        "filename": target.name,
        "rows": len(frame),
        "columns": len(frame.columns),
        "status": "Validated",
        "source": "Supabase",
        "table": table,
        "updated": datetime.now(timezone.utc).isoformat(),
    }
    try:
        frame.to_csv(tmp_target, index=False)
        os.replace(tmp_target, target)
        register_dataset(dataset)
    except Exception as exc:
        tmp_target.unlink(missing_ok=True)
        target.unlink(missing_ok=True)
        if isinstance(exc, HTTPException):
            raise
        raise HTTPException(status_code=500, detail="Could not persist ingested dataset") from exc

    return JSONResponse({"status": "ingested", "dataset": dataset})


def _safe_read_json(path: Path):
    if not path or not Path(path).exists():
        return None
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except Exception:
        return None


def _file_meta(path: Path):
    p = Path(path)
    if not p.exists():
        return {"path": str(p), "exists": False}
    try:
        stat = p.stat()
        return {
            "path": str(p),
            "exists": True,
            "size_bytes": stat.st_size,
            "updated_at": datetime.fromtimestamp(stat.st_mtime, tz=timezone.utc).isoformat(),
        }
    except Exception:
        return {"path": str(p), "exists": False}


def _read_jsonl_tail(path: Path, limit: int = 200):
    p = Path(path)
    if not p.exists():
        return []
    rows = []
    try:
        with p.open("r", encoding="utf-8") as fh:
            for line in fh:
                line = line.strip()
                if not line:
                    continue
                try:
                    rows.append(json.loads(line))
                except Exception:
                    continue
    except Exception:
        return []
    return rows[-limit:]


@app.get("/api/pipeline/health")
def pipeline_health(request: Request):
    require_api_key(request)
    job = _latest_completed_job()
    history = _read_jsonl_tail(OUTPUT_DIR / "incremental_history.jsonl", limit=100)
    last_history = history[-1] if history else None
    retrain_status = _safe_read_json(OUTPUT_DIR / "retrain_status.json") or {}

    # Basic stage health from known artifacts
    stage_defs = [
        ("profiling", OUTPUT_DIR / "profiling_summary.json"),
        ("standardize", OUTPUT_DIR / "upload_validation_report.json"),
        ("predictions", PREDICTIONS_PATH),
        ("clustering", OUTPUT_DIR / "entity_map.parquet"),
        ("master", OUTPUT_DIR / "master_customers.parquet"),
        ("evaluation", OUTPUT_DIR / "evaluation_report.json"),
    ]
    stages = []
    for name, path in stage_defs:
        meta = _file_meta(path)
        stages.append({
            "name": name,
            "status": "ok" if meta.get("exists") else "missing",
            **meta,
        })

    # Row counts when available
    row_counts = {}
    if job:
        row_counts = {
            "records_in": job.get("records_count", 0) or 0,
            "pairs_scored": job.get("pairs_scored", 0) or 0,
            "match": job.get("match_count", 0) or 0,
            "review": job.get("review_count", 0) or 0,
            "non_match": job.get("non_match_count", 0) or 0,
        }
    elif last_history:
        row_counts = {
            "records_in": last_history.get("rows", 0) or last_history.get("records_count", 0) or 0,
            "pairs_scored": last_history.get("pairs_scored", 0) or 0,
            "match": last_history.get("matches", 0) or 0,
            "review": last_history.get("review", 0) or 0,
            "non_match": last_history.get("non_matches", 0) or 0,
        }

    last_error = None
    retrain_state = retrain_status.get("status") if isinstance(retrain_status, dict) else None
    retrain_pid = retrain_status.get("pid") if isinstance(retrain_status, dict) else None
    if retrain_state == "running" and not _retrain_process_alive(retrain_pid):
        retrain_state = "stale"
        last_error = "Retrain status is stale; recorded process is not running."
    if retrain_state == "failed":
        last_error = retrain_status.get("error")
    if not last_error and job and str(job.get("status", "")).lower() in ("failed", "error"):
        last_error = job.get("error") or job.get("message")

    status = "unknown"
    if retrain_state == "stale":
        status = "stale"
    elif retrain_state == "failed":
        status = "failed"
    elif job:
        status = str(job.get("status", "unknown")).lower()
    elif last_history:
        status = "completed"

    return JSONResponse({
        "status": status,
        "last_job": job,
        "last_history": last_history,
        "row_counts": row_counts,
        "stages": stages,
        "retrain": {
            "status": retrain_state,
            "running": retrain_state == "running",
            "version": retrain_status.get("version"),
            "error": retrain_status.get("error"),
            "updated_at": retrain_status.get("updated_at") or retrain_status.get("finished_at") or retrain_status.get("started_at"),
        },
        "last_error": last_error,
        "generated_at": datetime.now(timezone.utc).isoformat(),
    })


@app.get("/api/data/quality")
def data_quality(request: Request):
    require_api_key(request)
    profiling = _safe_read_json(OUTPUT_DIR / "profiling_summary.json") or {}
    validation = _safe_read_json(OUTPUT_DIR / "upload_validation_report.json") or {}

    # Try to read profiling_report.csv for column-level issues
    issues = []
    report_path = OUTPUT_DIR / "profiling_report.csv"
    if report_path.exists():
        try:
            report_df = pd.read_csv(report_path)
            for _, row in report_df.head(200).iterrows():
                col = str(row.get("column") or row.get("Column") or row.get("name") or "")
                null_pct = row.get("null_pct") if "null_pct" in row else row.get("missing_pct")
                dup_pct = row.get("duplicate_pct") if "duplicate_pct" in row else None
                try:
                    null_pct_f = float(null_pct) if null_pct is not None and pd.notna(null_pct) else None
                except Exception:
                    null_pct_f = None
                try:
                    dup_pct_f = float(dup_pct) if dup_pct is not None and pd.notna(dup_pct) else None
                except Exception:
                    dup_pct_f = None
                if col and ((null_pct_f is not None and null_pct_f >= 0.2) or (dup_pct_f is not None and dup_pct_f >= 0.2)):
                    issues.append({
                        "column": col,
                        "null_pct": null_pct_f,
                        "duplicate_pct": dup_pct_f,
                        "type": "high_null" if (null_pct_f or 0) >= (dup_pct_f or 0) else "high_duplicate",
                    })
        except Exception:
            pass

    # Fallback issues from summary
    if not issues and isinstance(profiling.get("issues"), list):
        issues = profiling.get("issues")[:20]

    shape = profiling.get("shape") if isinstance(profiling.get("shape"), dict) else {}
    summary = {
        "rows": profiling.get("rows") or profiling.get("row_count") or shape.get("rows") or validation.get("row_count"),
        "columns": profiling.get("column_count") or shape.get("columns") or len(profiling.get("columns", [])) or validation.get("column_count"),
        "duplicate_rows": profiling.get("duplicate_rows") or profiling.get("duplicates"),
        "missing_required_columns": validation.get("missing_required_columns") or validation.get("missing_columns") or [],
        "invalid_format_count": validation.get("invalid_format_count") or validation.get("invalid_rows") or 0,
    }

    # Normalize numeric fields
    for k in ("rows", "columns", "duplicate_rows", "invalid_format_count"):
        v = summary.get(k)
        try:
            summary[k] = int(v) if v is not None and v != "" else None
        except Exception:
            pass

    status = "unknown"
    has_data = any(v is not None for v in [summary["rows"], summary["columns"]]) or bool(issues)
    if has_data:
        status = "warning" if (issues or summary.get("missing_required_columns") or (summary.get("duplicate_rows") or 0) > 0) else "ok"

    return JSONResponse({
        "status": status,
        "summary": summary,
        "issues": issues[:20],
        "profiling": {
            "available": bool(profiling),
            "generated_at": profiling.get("generated_at") or profiling.get("timestamp"),
            "source": str(OUTPUT_DIR / "profiling_summary.json"),
        },
        "validation": {
            "available": bool(validation),
            "generated_at": validation.get("generated_at") or validation.get("timestamp"),
            "source": str(OUTPUT_DIR / "upload_validation_report.json"),
        },
        "generated_at": datetime.now(timezone.utc).isoformat(),
    })


@app.get("/api/data/lineage")
def data_lineage(request: Request):
    require_api_key(request)
    datasets = _safe_read_json(DATASET_REGISTRY_PATH) or {}
    jobs = _safe_read_json(JOB_REGISTRY_PATH) or {}
    model = _safe_read_json(MODEL_PATH) or {}
    latest_job = _latest_completed_job()

    dataset_items = datasets.get("datasets", []) if isinstance(datasets, dict) else []
    active_dataset = None
    if latest_job and latest_job.get("dataset_id"):
        active_dataset = next((d for d in dataset_items if d.get("id") == latest_job.get("dataset_id")), None)
    if not active_dataset and dataset_items:
        active_dataset = dataset_items[0]

    artifacts = []
    for name, path in [
        ("predictions_parquet", PREDICTIONS_PATH),
        ("entity_map", OUTPUT_DIR / "entity_map.parquet"),
        ("master_customers", OUTPUT_DIR / "master_customers.parquet"),
        ("evaluation_report", OUTPUT_DIR / "evaluation_report.json"),
        ("profiling_summary", OUTPUT_DIR / "profiling_summary.json"),
    ]:
        artifacts.append({"name": name, **_file_meta(path)})

    return JSONResponse({
        "active_dataset": active_dataset,
        "latest_job": latest_job,
        "active_model": {
            "version": model.get("version"),
            "path": model.get("path"),
            "created_at": model.get("created_at"),
            "source": str(MODEL_PATH),
        },
        "artifacts": artifacts,
        "counts": {
            "datasets": len(dataset_items),
            "jobs": len(jobs.get("jobs", [])) if isinstance(jobs, dict) else 0,
        },
        "generated_at": datetime.now(timezone.utc).isoformat(),
    })


@app.get("/api/activity")
def get_activity_feed(request: Request, limit: int = Query(15, ge=1, le=50)):
    require_api_key(request)
    feed = []

    rows = query_review_audit(
        """
        SELECT record_id_l, record_id_r, decision, reviewer, reason, created_at
        FROM public.nexus_review_decision_audit
        ORDER BY created_at DESC, audit_id DESC
        LIMIT %s
        """,
        (limit,),
    )
    for row in rows:
        feed.append({
            "type": "review",
            "title": f"Review: {row.get('decision')} on {row.get('record_id_l')} ↔ {row.get('record_id_r')}",
            "detail": f"By {row.get('reviewer', 'unknown')} · {row.get('reason', 'No reason')[:60]}",
            "time": row.get("created_at"),
            "tone": "amber" if row.get("decision") == "REVIEW" else ("mint" if row.get("decision") == "MATCH" else "blue"),
        })

    # 2. Ingested datasets
    if DATASET_REGISTRY_PATH.exists():
        try:
            import json
            registry = json.loads(DATASET_REGISTRY_PATH.read_text(encoding="utf-8"))
            for ds in registry.get("datasets", [])[:limit]:
                feed.append({
                    "type": "dataset",
                    "title": f"Dataset {ds.get('name')}",
                    "detail": f"Source: {ds.get('source', 'Upload')} · {ds.get('rows', 0)} records",
                    "time": ds.get("updated"),
                    "tone": "blue",
                })
        except Exception:
            pass

    # 3. Processing runs
    try:
        job_reg = read_job_registry()
        for j in job_reg.get("jobs", [])[:limit]:
            feed.append({
                "type": "run",
                "title": f"Run {j.get('id')}",
                "detail": f"Dataset: {j.get('dataset_name', j.get('dataset_id'))} | Status: {j.get('status')}",
                "time": j.get("created_at"),
                "tone": "violet",
            })
    except Exception:
        pass

    # Sort descending by time
    def parse_time(item):
        t = item.get("time")
        if not t:
            return ""
        return str(t)

    feed.sort(key=parse_time, reverse=True)
    return JSONResponse({"activities": feed[:limit], "total": len(feed)})


_LOCAL_RECORD_CACHE: dict[str, dict] = {}


def _lookup_local_records(record_ids: list[str]) -> dict[str, dict]:
    wanted = {str(rid) for rid in record_ids if rid}
    if not wanted:
        return {}
    found = {rid: _LOCAL_RECORD_CACHE[rid] for rid in wanted if rid in _LOCAL_RECORD_CACHE}
    missing = wanted - set(found)
    if not missing:
        return found

    data_dir = PROJECT_ROOT / "data"
    files = sorted(data_dir.glob("raw/*.csv")) + sorted(data_dir.glob("raw/*.parquet"))
    cols_wanted = {"record_id", "first_name", "last_name", "email", "phone_number", "phone", "address", "city", "state", "country", "dob"}
    for path in files:
        if not missing:
            break
        try:
            if path.suffix.lower() == ".csv":
                import pandas as pd
                header = pd.read_csv(path, nrows=0)
                usecols = [c for c in header.columns if c in cols_wanted or c == "record_id"]
                if "record_id" not in usecols:
                    continue
                for chunk in pd.read_csv(path, usecols=usecols, chunksize=50000, dtype=str):
                    chunk = chunk.fillna("")
                    hit = chunk[chunk["record_id"].isin(missing)]
                    if hit.empty:
                        continue
                    for row in hit.to_dict("records"):
                        rid = str(row.get("record_id") or "")
                        if not rid:
                            continue
                        rec = {
                            "record_id": rid,
                            "first_name": row.get("first_name", ""),
                            "last_name": row.get("last_name", ""),
                            "email": row.get("email", ""),
                            "phone_number": row.get("phone_number", "") or row.get("phone", ""),
                            "dob": row.get("dob", ""),
                            "address": row.get("address", ""),
                            "city": row.get("city", ""),
                            "state": row.get("state", ""),
                            "country": row.get("country", ""),
                        }
                        _LOCAL_RECORD_CACHE[rid] = rec
                        found[rid] = rec
                        missing.discard(rid)
                    if not missing:
                        break
            elif path.suffix.lower() == ".parquet":
                import pandas as pd
                df = pd.read_parquet(path)
                if "record_id" not in df.columns:
                    continue
                usecols = [c for c in df.columns if c in cols_wanted]
                chunk = df[usecols].fillna("").astype(str)
                hit = chunk[chunk["record_id"].isin(missing)]
                for row in hit.to_dict("records"):
                    rid = str(row.get("record_id") or "")
                    if not rid:
                        continue
                    rec = {
                        "record_id": rid,
                        "first_name": row.get("first_name", ""),
                        "last_name": row.get("last_name", ""),
                        "email": row.get("email", ""),
                        "phone_number": row.get("phone_number", "") or row.get("phone", ""),
                        "dob": row.get("dob", ""),
                        "address": row.get("address", ""),
                        "city": row.get("city", ""),
                        "state": row.get("state", ""),
                        "country": row.get("country", ""),
                    }
                    _LOCAL_RECORD_CACHE[rid] = rec
                    found[rid] = rec
                    missing.discard(rid)
        except Exception:
            continue
    return found


@app.get("/api/supabase/entities")
def supabase_entities(
    request: Request,
    limit: int = Query(50, ge=1, le=200),
    min_members: int = Query(1, ge=1),
    run_id: str = Query(None),
):
    """List resolved entities and their master customer representation."""
    require_api_key(request)
    cache_key = f"entities:{run_id or 'default'}:{min_members}:{limit}"
    cached = _api_cache_get(cache_key)
    if cached is not None:
        return JSONResponse(cached)
    try:
        from api.db import get_supabase_connection
        with get_supabase_connection() as conn:
            with conn.cursor() as cur:
                cur.execute("SET TRANSACTION READ ONLY")
                active_run = run_id or _get_default_run_id()
                if not active_run:
                    cur.execute(
                        """
                        SELECT run_id::text FROM public.entity_map
                        WHERE run_id IS NOT NULL
                        ORDER BY updated_at DESC NULLS LAST
                        LIMIT 1
                        """
                    )
                    row = cur.fetchone()
                    active_run = str(row[0]) if row and row[0] else None

                where_sql = "1=1"
                params: list = []
                if active_run:
                    where_sql = "em.run_id = %s"
                    params.append(active_run)

                cur.execute(
                    f"""
                    WITH member_counts AS (
                        SELECT mem.entity_id, COUNT(*)::int AS member_count
                        FROM public.entity_membership mem
                        WHERE (%s::uuid IS NULL OR mem.run_id = %s::uuid)
                        GROUP BY mem.entity_id
                    ),
                    scoped_entities AS (
                        SELECT
                            em.entity_id,
                            em.master_record_id,
                            em.entity_status,
                            em.created_at,
                            em.updated_at,
                            COALESCE(mc_cnt.member_count, 0) AS member_count
                        FROM public.entity_map em
                        LEFT JOIN member_counts mc_cnt ON mc_cnt.entity_id = em.entity_id
                        WHERE {where_sql}
                    )
                    SELECT
                        se.entity_id,
                        se.master_record_id,
                        se.entity_status,
                        se.created_at,
                        se.updated_at,
                        mc.first_name,
                        mc.last_name,
                        mc.email,
                        mc.phone_number,
                        mc.city,
                        se.member_count
                    FROM scoped_entities se
                    LEFT JOIN public.master_customer_current mc
                        ON se.master_record_id = mc.source_record_id
                       AND (%s::uuid IS NULL OR mc.run_id = %s::uuid)
                    WHERE se.member_count >= %s
                    ORDER BY se.member_count DESC, se.entity_id
                    LIMIT %s
                    """,
                    [
                        active_run, active_run,
                        *params,
                        active_run, active_run,
                        min_members,
                        limit,
                    ],
                )
                columns = [
                    "entity_id", "master_record_id", "entity_status", "created_at", "updated_at",
                    "first_name", "last_name", "email", "phone_number", "city", "member_count"
                ]
                rows = cur.fetchall()

                cur.execute(
                    f"""
                    WITH member_counts AS (
                        SELECT mem.entity_id, COUNT(*)::int AS member_count
                        FROM public.entity_membership mem
                        WHERE (%s::uuid IS NULL OR mem.run_id = %s::uuid)
                        GROUP BY mem.entity_id
                    ),
                    scoped_entities AS (
                        SELECT em.entity_id, COALESCE(mc_cnt.member_count, 0) AS member_count
                        FROM public.entity_map em
                        LEFT JOIN member_counts mc_cnt ON mc_cnt.entity_id = em.entity_id
                        WHERE {where_sql}
                    )
                    SELECT
                        COUNT(*)::int AS total_entities,
                        COUNT(*) FILTER (WHERE member_count >= 2)::int AS total_clusters
                    FROM scoped_entities
                    """,
                    [active_run, active_run, *params],
                )
                count_row = cur.fetchone()
                total_entities = int(count_row[0] or 0)
                total_clusters = int(count_row[1] or 0)

                cur.execute(
                    """
                    SELECT COUNT(*)::int FROM public.entity_membership mem
                    WHERE (%s::uuid IS NULL OR mem.run_id = %s::uuid)
                    """,
                    [active_run, active_run],
                )
                total_records = int(cur.fetchone()[0] or 0)

        records = []
        for r in rows:
            d = dict(zip(columns, r))
            d["created_at"] = d["created_at"].isoformat() if d["created_at"] else None
            d["updated_at"] = d["updated_at"].isoformat() if d["updated_at"] else None
            records.append(d)

        missing_ids = [
            d.get("master_record_id")
            for d in records
            if d.get("master_record_id") and not any(d.get(k) for k in ("first_name", "last_name", "email", "phone_number", "city"))
        ]
        local = _lookup_local_records(missing_ids)
        for d in records:
            rid = d.get("master_record_id")
            src = local.get(str(rid)) if rid else None
            if not src:
                continue
            for k in ("first_name", "last_name", "email", "phone_number", "city"):
                if not d.get(k):
                    d[k] = src.get(k) or d.get(k)

        payload = {
            "entities": records,
            "total": len(records),
            "total_entities": total_entities,
            "total_clusters": total_clusters,
            "total_records": total_records,
            "run_id": active_run,
            "min_members": min_members,
        }
        _api_cache_set(cache_key, payload, ttl=45)
        # juga cache dengan key run_id aktual agar request berikutnya (default) kena
        if not run_id and active_run:
            _api_cache_set(f"entities:{active_run}:{min_members}:{limit}", payload, ttl=45)
        return JSONResponse(payload)
    except Exception as exc:
        raise HTTPException(status_code=503, detail=f"Failed to fetch entities: {type(exc).__name__}: {exc}")


@app.get("/api/supabase/entities/{entity_id}/members")
def supabase_entity_members(entity_id: str, request: Request, run_id: str = Query(None)):
    """List records associated with a specific resolved entity cluster."""
    require_api_key(request)
    try:
        from api.db import get_supabase_connection
        with get_supabase_connection() as conn:
            with conn.cursor() as cur:
                cur.execute("SET TRANSACTION READ ONLY")
                active_run = run_id or _get_default_run_id()
                if not active_run:
                    cur.execute(
                        """
                        SELECT run_id::text FROM public.entity_map
                        WHERE entity_id = %s AND run_id IS NOT NULL
                        ORDER BY updated_at DESC NULLS LAST
                        LIMIT 1
                        """,
                        (entity_id,),
                    )
                    row = cur.fetchone()
                    active_run = str(row[0]) if row and row[0] else None
                cur.execute(
                    """
                    SELECT
                        mem.entity_id,
                        mem.record_id,
                        mem.membership_source,
                        mem.created_at,
                        c.first_name,
                        c.last_name,
                        c.email,
                        c.phone_number,
                        c.dob,
                        c.address,
                        c.city,
                        c.state,
                        c.country
                    FROM public.entity_membership mem
                    LEFT JOIN public.customers c ON mem.record_id = c.record_id
                    WHERE mem.entity_id = %s
                      AND (%s::uuid IS NULL OR mem.run_id = %s::uuid)
                    ORDER BY mem.record_id
                    """,
                    (entity_id, active_run, active_run),
                )
                columns = [
                    "entity_id", "record_id", "membership_source", "created_at",
                    "first_name", "last_name", "email", "phone_number", "dob",
                    "address", "city", "state", "country"
                ]
                rows = cur.fetchall()

        records = []
        for r in rows:
            d = dict(zip(columns, r))
            d["created_at"] = d["created_at"].isoformat() if d["created_at"] else None
            d["dob"] = d["dob"].isoformat() if d["dob"] else None
            records.append(d)

        missing_ids = [
            d.get("record_id")
            for d in records
            if d.get("record_id") and not any(d.get(k) for k in ("first_name", "last_name", "email", "phone_number", "city", "address"))
        ]
        local = _lookup_local_records(missing_ids)
        for d in records:
            src = local.get(str(d.get("record_id") or ""))
            if not src:
                continue
            for k in ("first_name", "last_name", "email", "phone_number", "dob", "address", "city", "state", "country"):
                if not d.get(k):
                    d[k] = src.get(k) or d.get(k)

        return JSONResponse({"entity_id": entity_id, "members": records, "total": len(records)})
    except Exception as exc:
        raise HTTPException(status_code=503, detail=f"Failed to fetch entity members: {type(exc).__name__}: {exc}")


@app.post("/api/entity-map/rebuild")
def rebuild_entity_map(request: Request, run_id: str = Query(None)):
    """Rebuild entity_map and entity_membership from MATCH predictions for a given run_id.
    
    This re-derives the entity clusters from the latest prediction pairs (MATCH decision),
    replacing any previously built entity map. Useful after a new SPLINK run completes.
    """
    require_api_key(request)
    target_run = run_id or _get_default_run_id()
    if not target_run:
        raise HTTPException(
            status_code=400,
            detail="No run_id specified and no default run found. Provide run_id parameter.",
        )
    result = build_entity_map_from_run(target_run)
    if result is None and not run_id:
        fallback = _get_default_run_id()
        if fallback and fallback != target_run:
            target_run = fallback
            result = build_entity_map_from_run(target_run)
    if result is None:
        raise HTTPException(status_code=404, detail=f"Tidak ada data prediksi untuk run_id {target_run}")
    invalidate_api_cache(("entities:", "stats:"))
    return JSONResponse({"status": "rebuilt", "run_id": target_run, **result})


@app.get("/api/supabase/conflicts")
def supabase_conflicts(
    request: Request,
    status: str | None = Query(None),
    conflict_type: str | None = Query(None),
):
    """List entity conflicts, optionally filtered by status and type."""
    require_api_key(request)
    clauses = []
    params = []
    if status is not None:
        clauses.append("status = %s")
        params.append(status.upper())
    if conflict_type is not None:
        clauses.append("conflict_type = %s")
        params.append(conflict_type.upper())
    where = f" WHERE {' AND '.join(clauses)}" if clauses else ""

    try:
        from api.db import get_supabase_connection
        with get_supabase_connection() as conn:
            with conn.cursor() as cur:
                cur.execute("SET TRANSACTION READ ONLY")
                cur.execute(
                    f"""
                    SELECT conflict_id, entity_id, record_id_l, record_id_r, conflict_type, description, status, created_at
                    FROM public.entity_conflict{where}
                    ORDER BY created_at DESC
                    """,
                    tuple(params),
                )
                columns = ["conflict_id", "entity_id", "record_id_l", "record_id_r", "conflict_type", "description", "status", "created_at"]
                rows = cur.fetchall()

        records = []
        for r in rows:
            d = dict(zip(columns, r))
            d["conflict_id"] = str(d["conflict_id"])
            d["created_at"] = d["created_at"].isoformat() if d["created_at"] else None
            records.append(d)

        return JSONResponse({"conflicts": records, "total": len(records)})
    except Exception as exc:
        raise HTTPException(status_code=503, detail=f"Failed to fetch conflicts: {type(exc).__name__}: {exc}")


@app.post("/api/supabase/conflicts/{conflict_id}/resolve")
def resolve_supabase_conflict(
    conflict_id: str,
    request: Request,
    payload: dict | None = Body(default=None),
):
    """Update the workflow status of one documented entity conflict."""
    require_api_key(request)
    allowed_statuses = {"OPEN", "RESOLVED", "DISMISSED"}
    next_status = str((payload or {}).get("status", "RESOLVED")).upper()
    if next_status not in allowed_statuses:
        raise HTTPException(status_code=422, detail=f"Unsupported conflict status: {next_status}")
    try:
        uuid.UUID(str(conflict_id))
    except ValueError as exc:
        raise HTTPException(status_code=422, detail="Invalid conflict_id") from exc

    try:
        from api.db import get_supabase_connection
        with get_supabase_connection() as conn:
            try:
                with conn.cursor() as cur:
                    cur.execute(
                        """
                        UPDATE public.entity_conflict
                        SET status = %s
                        WHERE conflict_id = %s
                        RETURNING conflict_id, status
                        """,
                        (next_status, conflict_id),
                    )
                    row = cur.fetchone()
                if row is None:
                    raise HTTPException(status_code=404, detail="Conflict not found")
                conn.commit()
            except Exception:
                conn.rollback()
                raise

        return JSONResponse({"conflict_id": str(row[0]), "status": row[1]})
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(status_code=503, detail=f"Failed to resolve conflict: {type(exc).__name__}: {exc}")


@app.post("/api/connections/test")
def test_connection(payload: dict = Body(default={}), request: Request = None):
    """Test koneksi PostgreSQL lewat backend. Password tidak dikirim balik."""
    require_api_key(request)
    payload = payload or {}
    host = str(payload.get("host") or os.environ.get("POSTGRES_HOST", "localhost")).strip()
    port = str(payload.get("port") or os.environ.get("POSTGRES_PORT", "5432")).strip()
    database = str(payload.get("database") or os.environ.get("POSTGRES_DB", "crm")).strip()
    user = str(payload.get("user") or os.environ.get("POSTGRES_USER", "crm_user")).strip()
    password = payload.get("password")
    if password is None or str(password) == "":
        password = os.environ.get("POSTGRES_PASSWORD")
    sslmode = str(payload.get("sslmode") or os.environ.get("POSTGRES_SSLMODE", "prefer")).strip()

    if not password:
        raise HTTPException(status_code=400, detail="Password PostgreSQL belum diisi dan POSTGRES_PASSWORD tidak tersedia.")

    try:
        port_int = int(port)
    except Exception:
        raise HTTPException(status_code=400, detail="Port PostgreSQL tidak valid.")

    try:
        import psycopg2

        conn = psycopg2.connect(
            host=host,
            port=port_int,
            dbname=database,
            user=user,
            password=str(password),
            sslmode=sslmode,
            connect_timeout=5,
        )
        try:
            with conn.cursor() as cur:
                cur.execute("SELECT 1")
                cur.fetchone()
                cur.execute("SHOW server_version")
                server_version = cur.fetchone()[0]
                cur.execute("SHOW transaction_read_only")
                read_only_raw = str(cur.fetchone()[0]).lower()
                read_only = read_only_raw in {"on", "true", "1"}
        finally:
            conn.close()

        return JSONResponse({
            "status": "connected",
            "host": host,
            "port": port_int,
            "database": database,
            "user": user,
            "sslmode": sslmode,
            "read_only": read_only,
            "server_version": server_version,
            "checked_at": datetime.now(timezone.utc).isoformat(),
            "detail": "Koneksi PostgreSQL berhasil diuji lewat backend.",
        })
    except HTTPException:
        raise
    except Exception as exc:
        logger.warning("PostgreSQL connection test failed: %s", exc)
        raise HTTPException(status_code=400, detail=f"Koneksi PostgreSQL gagal: {type(exc).__name__}: {exc}")


@app.get("/api/database/status")
def database_status(request: Request):
    """Read-only health check. Supabase is the configured source database."""
    return supabase_status(request)


@app.get("/api/database/tables")
def database_tables(request: Request):
    """Tables exposed from Supabase public schema."""
    payload = json.loads(supabase_tables(request).body)
    payload["tables"] = [t for t in payload["tables"] if t in SUPABASE_TABLES]
    payload["total"] = len(payload["tables"])
    payload["ingestible_tables"] = [
        "customers",
        "processed_customers",
        "master_customer_current",
        "entity_map",
        "entity_membership",
        "entity_conflict",
        "dedup_outputs",
        "review_queue_records",
    ]
    return JSONResponse(payload)


@app.get("/api/database/tables/{table}/columns")
def database_table_columns(table: str, request: Request):
    """Column metadata from the Supabase public schema."""
    return supabase_table_columns(table, request)


@app.post("/api/database/ingest")
def database_ingest(data: dict, request: Request):
    """Copy rows from Supabase into the workspace dataset registry."""
    return supabase_ingest(data, request)


def validate_column_mapping(mapping, columns):
    if not isinstance(mapping, dict):
        raise HTTPException(status_code=422, detail="column_mapping must be an object")
    targets = set(upload_targets())
    available = set(map(str, columns))
    for source, target in mapping.items():
        if source not in available:
            raise HTTPException(status_code=422, detail=f"Unknown source column: {source}")
        if target and target not in targets:
            raise HTTPException(status_code=422, detail=f"Unsupported target column: {target}")


@app.post("/api/datasets/inspect")
async def inspect_upload(request: Request, file: UploadFile = File(...)):
    require_api_key(request)
    content = await file.read()
    if len(content) > 10 * 1024 * 1024:
        raise HTTPException(status_code=400, detail="File too large. Maximum size is 10MB.")
    suffix = Path(file.filename).suffix.lower()
    if suffix not in {".csv", ".parquet"}:
        raise HTTPException(status_code=400, detail="Only CSV or Parquet files are supported")
    try:
        frame = read_upload_frame(content, suffix)
    except Exception as exc:
        raise HTTPException(status_code=422, detail=f"Invalid dataset file: {exc}")
    columns = [str(column) for column in frame.columns]
    suggested = suggest_column_mapping(columns)
    preview_frame = prepare_upload_frame(frame.copy(), suggested)
    schema_report = build_dataset_schema_report(preview_frame, mapping=suggested, source_columns=columns)
    return JSONResponse({
        "columns": columns,
        "rows": len(frame),
        "targets": upload_targets(),
        "suggested_mapping": suggested,
        "schema_report": schema_report,
    })


@app.post("/api/datasets/upload")
async def upload_dataset(
    request: Request,
    file: UploadFile = File(...),
    column_mapping: Annotated[str | None, Form()] = None,
):
    require_api_key(request)
    content = await file.read()
    if len(content) > 10 * 1024 * 1024:
        raise HTTPException(status_code=400, detail="File too large. Maximum size is 10MB.")
    suffix = Path(file.filename).suffix.lower()
    if suffix not in {".csv", ".parquet"}:
        raise HTTPException(status_code=400, detail="Only CSV or Parquet files are supported")
    mapping = None
    if column_mapping:
        try:
            mapping = json.loads(column_mapping)
        except json.JSONDecodeError as exc:
            raise HTTPException(status_code=422, detail="column_mapping must be valid JSON") from exc

    DATASET_UPLOAD_DIR.mkdir(parents=True, exist_ok=True)
    dataset_id = f"DS-{uuid.uuid4().hex[:8].upper()}"
    target = DATASET_UPLOAD_DIR / f"{dataset_id}{suffix}"
    source_target = DATASET_UPLOAD_DIR / f"{dataset_id}__source{suffix}"
    target.write_bytes(content)
    source_target.write_bytes(content)
    try:
        frame = read_upload_frame(content, suffix)
        source_columns = [str(c) for c in frame.columns]
        if mapping is not None:
            validate_column_mapping(mapping, frame.columns)

        # Apply mapping first
        frame = prepare_upload_frame(frame, mapping)
        if suffix == ".parquet":
            frame.to_parquet(target, index=False)
        else:
            frame.to_csv(target, index=False)

        # Then validate final frame structure
        frame = validate_dataset_frame(frame)
        schema_report = build_dataset_schema_report(frame, mapping=mapping, source_columns=source_columns)

        dataset = {
            "id": dataset_id,
            "name": file.filename,
            "filename": target.name,
            "source_filename": source_target.name,
            "rows": len(frame),
            "columns": len(frame.columns),
            "status": "Validated",
            "schema_status": schema_report["status"],
            "schema_status_label": schema_report["status_label"],
            "column_mapping": {str(k): str(v) for k, v in (mapping or {}).items()},
            "source_columns": source_columns,
            "schema_report": schema_report,
            "updated": datetime.now(timezone.utc).isoformat(),
        }
    except HTTPException:
        target.unlink(missing_ok=True)
        source_target.unlink(missing_ok=True)
        raise
    except Exception as exc:
        target.unlink(missing_ok=True)
        source_target.unlink(missing_ok=True)
        raise HTTPException(status_code=422, detail=f"Invalid dataset file: {exc}")

    try:
        register_dataset(dataset)
    except HTTPException:
        target.unlink(missing_ok=True)
        source_target.unlink(missing_ok=True)
        raise
    return JSONResponse({"status": "uploaded", "dataset": dataset, "schema_report": schema_report})


def sync_predictions_to_supabase(predictions, run_id=None):
    """Upsert hasil run baru ke public.predictions untuk satu run_id."""
    required = {"record_id_l", "record_id_r", "decision"}
    if not required.issubset(predictions.columns):
        raise HTTPException(
            status_code=500,
            detail="Splink output is missing required prediction columns",
        )
    from api.db import get_supabase_connection
    from psycopg2.extras import execute_values

    model_version = read_model_version() or "splink-5.0.0"
    run_id = run_id or str(uuid.uuid4())
    rows = []
    for row in predictions.to_dict(orient="records"):
        record_id_l = str(row["record_id_l"])
        record_id_r = str(row["record_id_r"])
        if not record_id_l or not record_id_r:
            continue
        rows.append((
            record_id_l,
            record_id_r,
            clean_pair_probability(row.get("match_probability")),
            str(row["decision"]),
            model_version,
            run_id,
        ))
    if not rows:
        return 0

    with get_supabase_connection() as conn:
        with conn:
            with conn.cursor() as cur:
                execute_values(
                    cur,
                    """
                    INSERT INTO public.predictions
                        (record_id_l, record_id_r, match_probability, decision, model_version, run_id)
                    VALUES %s
                    ON CONFLICT (run_id, record_id_l, record_id_r) DO UPDATE
                    SET match_probability = EXCLUDED.match_probability,
                        decision = EXCLUDED.decision,
                        model_version = EXCLUDED.model_version,
                        updated_at = NOW()
                    """,
                    rows,
                    page_size=5000,
                )
    invalidate_predictions_cache()
    return len(rows)


def persist_predictions_to_supabase(predictions):
    required = {"record_id_l", "record_id_r", "decision"}
    if not required.issubset(predictions.columns):
        raise HTTPException(
            status_code=500,
            detail="Splink output is missing required Supabase columns",
        )

    import psycopg2
    from api.db import get_supabase_connection

    model_version = read_model_version() or "splink-5.0.0"
    saved = 0
    try:
        with get_supabase_connection() as connection:
            with connection:
                with connection.cursor() as cursor:
                    for row in predictions.to_dict(orient="records"):
                        record_id_l = str(row["record_id_l"])
                        record_id_r = str(row["record_id_r"])
                        if not record_id_l or not record_id_r:
                            raise HTTPException(
                                status_code=422,
                                detail="Splink output contains an empty record identifier",
                            )
                        probability = clean_pair_probability(row.get("match_probability"))
                        weight = clean_pair_probability(row.get("match_weight"))
                        decision = str(row["decision"])
                        values = (
                            record_id_l,
                            record_id_r,
                            probability,
                            weight,
                            decision,
                            model_version,
                        )
                        cursor.execute(
                            """
                            INSERT INTO public.dedup_outputs
                                (record_id_l, record_id_r, match_probability,
                                 match_weight, decision, model_version)
                            VALUES (%s, %s, %s, %s, %s, %s)
                            ON CONFLICT DO NOTHING
                            RETURNING pair_id
                            """,
                            values,
                        )
                        existing = cursor.fetchone()
                        if existing is None:
                            cursor.execute(
                                """
                                SELECT pair_id
                                FROM public.dedup_outputs
                                WHERE (record_id_l = %s AND record_id_r = %s)
                                   OR (record_id_l = %s AND record_id_r = %s)
                                LIMIT 1
                                FOR UPDATE
                                """,
                                (record_id_l, record_id_r, record_id_r, record_id_l),
                            )
                            existing = cursor.fetchone()
                            if existing is None:
                                raise HTTPException(
                                    status_code=409,
                                    detail="Supabase output conflicts with an existing record pair",
                                )
                            cursor.execute(
                                """
                                UPDATE public.dedup_outputs
                                SET match_probability = %s,
                                    match_weight = %s,
                                    decision = %s,
                                    model_version = %s,
                                    created_at = NOW()
                                WHERE pair_id = %s
                                """,
                                (probability, weight, decision, model_version, existing[0]),
                            )
                        saved += 1
    except psycopg2.Error as exc:
        raise HTTPException(
            status_code=503,
            detail="Could not persist job outputs to Supabase",
        ) from exc
    return saved


def write_job_output(predictions, job_id, destination):
    if destination.get("type") not in {"local", "supabase"}:
        raise HTTPException(status_code=422, detail="Output destination type is not supported")
    output_root = OUTPUT_DIR / "jobs" / job_id
    output_path = output_root / "splink_predictions.parquet"
    temporary_path = output_root / f".splink_predictions.{uuid.uuid4().hex}.tmp"
    output_root.mkdir(parents=True, exist_ok=True)
    try:
        predictions.to_parquet(temporary_path, index=False)
        temporary_path.replace(output_path)
    except Exception:
        temporary_path.unlink(missing_ok=True)
        raise

    if destination["type"] == "supabase":
        persist_predictions_to_supabase(predictions)
    invalidate_predictions_cache()
    return {
        "destination_id": destination["id"],
        "destination_name": destination["name"],
        "type": destination["type"],
        "file": output_path.relative_to(OUTPUT_DIR).as_posix(),
    }


@app.post("/api/jobs")
def create_job(request: Request, data: dict):
    require_api_key(request)
    global _predictions_df, _customers_df
    dataset_id = str(data.get("dataset_id", "")).strip()
    if not dataset_id:
        raise HTTPException(status_code=422, detail="dataset_id is required")
    engine, destination = resolve_job_configuration(data)
    registry = read_dataset_registry()
    datasets = {item["id"]: item for item in registry["datasets"] if "id" in item}
    if dataset_id not in datasets:
        raise HTTPException(status_code=404, detail="Dataset not found")

    dataset = datasets[dataset_id]
    file_path = DATASET_UPLOAD_DIR / dataset.get("filename", f"{dataset_id}.csv")
    if not file_path.exists():
        raise HTTPException(status_code=404, detail="Dataset file not found on disk")

    import time
    started = time.perf_counter()
    job_started_at = datetime.now(timezone.utc).isoformat()
    job_id = f"RUN-{datetime.now(timezone.utc).strftime('%Y%m%d')}-{uuid.uuid4().hex[:6].upper()}"

    try:
        suffix = file_path.suffix.lower()
        if suffix == ".parquet":
            df_raw = pd.read_parquet(file_path)
        else:
            df_raw = pd.read_csv(file_path)

        validate_dataset_frame(df_raw)

        from src.standardize import standardize
        from src.splink_model import add_decision, apply_business_rules
        from splink import DuckDBAPI, Linker

        std_df = standardize(df_raw)

        from splink import SettingsCreator
        available_cols = infer_selected_columns_from_df(std_df)
        requested = data.get("selected_columns")
        if isinstance(requested, list) and requested:
            requested = [str(c) for c in requested]
            valid_cols = [c for c in requested if c in available_cols]
            if not valid_cols:
                raise HTTPException(
                    status_code=422,
                    detail=f"None of the selected columns are available in this dataset. Available: {available_cols}",
                )
        else:
            valid_cols = available_cols
        config = build_dynamic_settings_from_columns(valid_cols)
        model_settings = SettingsCreator(
            link_type="dedupe_only",
            unique_id_column_name="record_id",
            comparisons=config["comparisons"],
            blocking_rules_to_generate_predictions=config["blocking_rules"],
        )

        db_api = DuckDBAPI()
        sdf = db_api.register(std_df, table_name="input_data")
        linker = Linker(sdf, model_settings)

        pred_df = add_decision(linker.inference.predict().as_pandas_dataframe())
        pred_df = apply_business_rules(pred_df, verbose=False)

        duration = round(time.perf_counter() - started, 2)
        run_meta = {
            "artifact": "splink_predictions",
            "scope": "job",
            "source": dataset_id,
            "job_id": job_id,
            "engine_id": engine["id"],
            "output_destination_id": destination["id"],
            "input_rows": len(df_raw),
            "pairs_scored": len(pred_df),
            "selected_columns": valid_cols,
            "created_at": datetime.now(timezone.utc).isoformat(),
            "runtime_seconds": duration,
        }

        run_id = str(uuid.uuid4())
        job_output = write_job_output(pred_df, job_id, destination)
        PREDICTIONS_PATH.parent.mkdir(parents=True, exist_ok=True)
        pred_df.to_parquet(PREDICTIONS_PATH, index=False)
        from src.config import write_meta
        write_meta(PREDICTIONS_PATH, **run_meta)
        global _predictions_df, _predictions_mtime, _predictions_source, _customers_df, _customers_mtime
        _predictions_df = pred_df
        _predictions_mtime = PREDICTIONS_PATH.stat().st_mtime_ns
        _predictions_source = "parquet"
        try:
            sync_predictions_to_supabase(pred_df, run_id=run_id)
            sync_entity_map_to_supabase(pred_df, run_id=run_id)
        except Exception as exc:
            logger.warning("Could not sync new run output to Supabase: %s", exc)

        PROCESSED_DATA_PATH.parent.mkdir(parents=True, exist_ok=True)
        std_df.to_parquet(PROCESSED_DATA_PATH, index=False)
        write_meta(PROCESSED_DATA_PATH, **run_meta)
        _customers_df = std_df
        _customers_mtime = PROCESSED_DATA_PATH.stat().st_mtime_ns

        decision_counts = pred_df["decision"].value_counts() if "decision" in pred_df.columns else {}
        completed_at = datetime.now(timezone.utc).isoformat()
        job_record = {
            "id": job_id,
            "run_id": run_id,
            "run_name": data.get("run_name") or f"{dataset.get('name', dataset_id)} {completed_at[:10]}",
            "dataset_id": dataset_id,
            "dataset_name": dataset.get("name", dataset_id),
            "dataset_source": infer_dataset_source(dataset_id),
            "status": "Completed",
            "records_count": len(df_raw),
            "pairs_scored": len(pred_df),
            "match_count": int(decision_counts.get("MATCH", 0)),
            "review_count": int(decision_counts.get("REVIEW", 0)),
            "non_match_count": int(decision_counts.get("NON_MATCH", 0)),
            "decision_counts_source": "recorded",
            "model_version": read_model_version(),
            "selected_columns": valid_cols,
            "engine_id": engine["id"],
            "engine_name": engine["name"],
            "output_destination_id": destination["id"],
            "output_destination_name": destination["name"],
            "output_type": destination["type"],
            "output_file": job_output["file"],
            "duration": f"{duration}s",
            "started_at": job_started_at,
            "completed_at": completed_at,
            "created_at": run_meta["created_at"],
        }

        # Update job registry
        reg = read_job_registry()
        reg["jobs"].insert(0, job_record)
        write_job_registry(reg)

        return JSONResponse({"status": "success", "job": enrich_job_for_api(job_record)})

    except HTTPException as exc:
        duration = round(time.perf_counter() - started, 2)
        error_message = (
            exc.detail
            if exc.status_code < 500
            else "Pipeline failed; contact support with the job ID."
        )
        if exc.status_code >= 500:
            logger.error("Job %s failed with HTTP %s", job_id, exc.status_code)
        failed_job = {
            "id": job_id,
            "run_name": data.get("run_name") or f"{dataset.get('name', dataset_id)} {datetime.now(timezone.utc).date().isoformat()}",
            "dataset_id": dataset_id,
            "dataset_name": dataset.get("name", dataset_id),
            "dataset_source": infer_dataset_source(dataset_id),
            "status": "Failed",
            "error": error_message,
            "duration": f"{duration}s",
            "started_at": job_started_at,
            "completed_at": datetime.now(timezone.utc).isoformat(),
            "created_at": datetime.now(timezone.utc).isoformat(),
        }
        reg = read_job_registry()
        reg["jobs"].insert(0, failed_job)
        write_job_registry(reg)
        raise
    except Exception as exc:
        logger.error("Job %s failed with %s", job_id, type(exc).__name__)
        duration = round(time.perf_counter() - started, 2)
        failed_job = {
            "id": job_id,
            "run_name": data.get("run_name") or f"{dataset.get('name', dataset_id)} {datetime.now(timezone.utc).date().isoformat()}",
            "dataset_id": dataset_id,
            "dataset_name": dataset.get("name", dataset_id),
            "dataset_source": infer_dataset_source(dataset_id),
            "status": "Failed",
            "error": "Pipeline failed; contact support with the job ID.",
            "duration": f"{duration}s",
            "started_at": job_started_at,
            "completed_at": datetime.now(timezone.utc).isoformat(),
            "created_at": datetime.now(timezone.utc).isoformat(),
        }
        reg = read_job_registry()
        reg["jobs"].insert(0, failed_job)
        write_job_registry(reg)
        raise HTTPException(
            status_code=500,
            detail=f"Deduplication pipeline failed; job_id={job_id}",
        ) from exc


def _job_timestamp(job) -> datetime | None:
    raw = job.get("started_at") or job.get("created_at")
    if not raw:
        return None
    try:
        parsed = datetime.fromisoformat(str(raw).replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed


@app.get("/api/jobs")
def list_jobs(
    request: Request,
    page: int = Query(1, ge=1),
    per_page: int = Query(50, ge=1, le=100),
    status: str | None = Query(None),
    date_from: str | None = Query(None),
    date_to: str | None = Query(None),
    q: str | None = Query(None),
):
    require_api_key(request)
    # Query() default hanya objek penanda; saat dipanggil langsung nilainya bukan str.
    status = status if isinstance(status, str) else None
    date_from = date_from if isinstance(date_from, str) else None
    date_to = date_to if isinstance(date_to, str) else None
    q = q if isinstance(q, str) else None
    registry = read_job_registry()
    jobs = registry["jobs"]

    if status:
        wanted = {item.strip().lower() for item in status.split(",") if item.strip()}
        jobs = [
            job for job in jobs
            if str(job.get("status", "")).strip().lower() in wanted
        ]

    def parse_boundary(value, name, *, end_of_day=False):
        if not value:
            return None
        try:
            parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError as exc:
            raise HTTPException(
                status_code=422,
                detail=f"{name} must be ISO-8601, e.g. 2026-12-01 or 2026-12-01T00:00:00",
            ) from exc
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
        if end_of_day and len(value.strip()) <= 10:
            parsed = parsed.replace(hour=23, minute=59, second=59, microsecond=999999)
        return parsed

    lower = parse_boundary(date_from, "date_from")
    upper = parse_boundary(date_to, "date_to", end_of_day=True)
    if lower or upper:
        filtered = []
        for job in jobs:
            stamp = _job_timestamp(job)
            if stamp is None:
                continue
            if lower and stamp < lower:
                continue
            if upper and stamp > upper:
                continue
            filtered.append(job)
        jobs = filtered

    if q:
        needle = q.strip().lower()
        jobs = [
            job for job in jobs
            if needle in " ".join(
                str(job.get(field, ""))
                for field in ("id", "dataset_name", "dataset_id", "run_name")
            ).lower()
        ]

    total = len(jobs)
    start = (page - 1) * per_page
    page_jobs = [enrich_job_for_api(job) for job in jobs[start:start + per_page]]
    return JSONResponse({
        "jobs": page_jobs,
        "total": total,
        "page": page,
        "per_page": per_page,
    })


@app.get("/api/jobs/{job_id}")
def get_job(job_id: str, request: Request):
    require_api_key(request)
    registry = read_job_registry()
    job = next((item for item in registry["jobs"] if item["id"] == job_id), None)
    if job is None:
        raise HTTPException(status_code=404, detail="Job not found")
    return JSONResponse(enrich_job_for_api(job))


@app.get("/api/jobs/{job_id}/results")
def get_job_results(job_id: str, request: Request, page: int = 1, per_page: int = 50):
    """Return results summary or scored pairs for a given job."""
    require_api_key(request)
    if page < 1 or per_page < 1 or per_page > 100:
        raise HTTPException(status_code=422, detail="page must be positive and per_page must be from 1 to 100")
    registry = read_job_registry()
    job = next((item for item in registry["jobs"] if item["id"] == job_id), None)
    if job is None:
        raise HTTPException(status_code=404, detail="Job not found")

    output_file = job.get("output_file")
    if output_file:
        output_root = (OUTPUT_DIR / "jobs").resolve()
        output_path = (OUTPUT_DIR / output_file).resolve()
        try:
            output_path.relative_to(output_root)
        except ValueError as exc:
            raise HTTPException(status_code=500, detail="Job output path is invalid") from exc
        if not output_path.is_file():
            raise HTTPException(status_code=404, detail="Job output file not found")
        df = pd.read_parquet(output_path)
    else:
        df = get_predictions()
    if df is None:
        return JSONResponse({"job_id": job_id, "pairs": [], "total": 0, "page": page, "per_page": per_page})
    
    total = len(df)
    start = (page - 1) * per_page
    sliced = df.iloc[start:start + per_page]
    return JSONResponse({
        "job_id": job_id,
        "job": job,
        "pairs": [
            {
                "record_id_l": row["record_id_l"],
                "record_id_r": row["record_id_r"],
                "match_probability": float(row["match_probability"]) if pd.notna(row.get("match_probability")) else None,
                "decision": row.get("decision", "REVIEW"),
            }
            for _, row in sliced.iterrows()
        ],
        "total": total,
        "page": page,
        "per_page": per_page,
    })


@app.post("/api/run-dedup")
def run_dedup(
    selected_columns: list[str] | None = None,
    scope: str = Query("sample", pattern="^(sample|full)$"),
    request: Request = None,
    dataset_id: str | None = None,
):

    require_api_key(request)
    if not dataset_id:
        raise HTTPException(
            status_code=422,
            detail="dataset_id is required; seed/demo datasets cannot be executed",
        )
    import json
    if DATASET_REGISTRY_PATH.exists():
        registry = json.loads(DATASET_REGISTRY_PATH.read_text(encoding="utf-8"))
        datasets = {item["id"]: item for item in registry.get("datasets", [])}
    else:
        datasets = {}
    if dataset_id not in datasets:
        raise HTTPException(status_code=404, detail="Dataset not found")
    raise HTTPException(
        status_code=501,
        detail="Uploaded dataset validation is available, but external dataset pipeline execution is not connected",
    )
    
    import pandas as pd
    from src.config import PROCESSED_DATA_PATH, OUTPUT_DIR, PREDICTIONS_PATH
    from src.load_data import load_data
    
    # --- Validasi dan persiapan kolom ---
    # Muat data untuk melihat kolom yang tersedia
    try:
        df_raw = load_data(full=(scope == "full"))
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Gagal memuat data: {e}")
    
    # Dapatkan daftar kolom standar yang valid
    valid_cols = infer_selected_columns_from_df(df_raw)
    
    selected_columns = list(selected_columns or [])

    # Validasi: jika selected_columns kosong, gunakan semua yang valid
    if not selected_columns:
        selected_columns = valid_cols
        info_msg = f"Tidak ada pemilihan kolom. Menggunakan semua {len(selected_columns)} kolom standar yang tersedia."
    else:
        # Filter selected_columns hanya yang valid
        selected_valid = [c for c in selected_columns if c in valid_cols]
        if not selected_valid:
            return JSONResponse({
                "status": "error",
                "message": f"Tidak ada kolom dari {selected_columns} valid untuk pencocokan. "
                           f"Kolom yang tersedia: {', '.join(valid_cols)}"
            }, status_code=400)
        selected_columns = selected_valid
        info_msg = f"Menggunakan {len(selected_columns)} kolom yang dipilih: {', '.join(selected_columns)}"
    
    # --- Build Splink configuration dari kolom yang dipilih ---
    try:
        config = build_dynamic_settings_from_columns(selected_columns)
    except ValueError as ve:
        return JSONResponse({
            "status": "error",
            "message": str(ve)
        }, status_code=400)
    
    # --- Train & Predict dengan konfigurasi dinamis ---
    from splink import DuckDBAPI, Linker, SettingsCreator
    import time
    
    started = time.perf_counter()
    
    # Register data ke DuckDB API
    db_api = DuckDBAPI()
    sdf = db_api.register_table(df_raw)
    
    # Buat Linker dengan konfigurasi dinamis (tanpa training EM ulang jika sudah ada model)
    # Kita gunakan konfigurasi yang baru dibangun, tapi linker akan estimate params-nya
    linker = Linker(sdf, config["comparisons"], blocking_rules=config["blocking_rules"])
    
    # Estimasi parameter (EM) — gagal → kembalikan error jelas, jangan pakai placeholder
    try:
        linker.training.estimate_u_using_random_sampling(max_pairs=100000, seed=42)
        linker.training.estimate_probability_two_random_records_match(
            DETERMINISTIC_RULES, recall=LAMBDA_RECALL_ASSUMPTION
        )
    except Exception as e:
        raise HTTPException(
            status_code=500,
            detail=f"Gagal estimasi parameter Splink: {type(e).__name__}: {e}. "
                   "Coba kurangi jumlah kolom atau gunakan scope=sample.",
        )
    
    # Prediksi dan tambahkan decision
    pred_df = add_decision(linker.inference.predict().as_pandas_dataframe())
    pred_df = add_decision_dynamic(pred_df, MATCH_THRESHOLD, REVIEW_THRESHOLD)
    
    # Tambahkan business rules (opsional, tetap pakai kolom standar)
    from src.splink_model import apply_business_rules
    pred_df = apply_business_rules(pred_df, verbose=False)
    
    # Simpan hasil
    out_path = PREDICTIONS_PATH if scope == "full" else (OUTPUT_DIR / "splink_predictions_sample.parquet")
    out_path.parent.mkdir(parents=True, exist_ok=True)
    from src.config import atomic_write_parquet
    atomic_write_parquet(pred_df, out_path)
    
    runtime = round(time.perf_counter() - started, 2)
    
    # Hitung statistik
    decisions = pred_df["decision"].value_counts().to_dict()
    total = len(pred_df)
    
    return JSONResponse({
        "status": "success",
        "scope": scope,
        "selected_columns": selected_columns,
        "total_records": len(df_raw),
        "pairs_scored": total,
        "decisions": decisions,
        "match_rate": decisions.get("MATCH", 0) / total if total else 0,
        "review_rate": decisions.get("REVIEW", 0) / total if total else 0,
        "non_match_rate": decisions.get("NON_MATCH", 0) / total if total else 0,
        "runtime_seconds": runtime,
        "message": info_msg,
        "config_summary": {
            "comparisons_count": len(config["comparisons"]),
            "blocking_rules": [r.pattern for r in config["blocking_rules"]] if config["blocking_rules"] else "default"
        }
    })


@app.get("/health")
@app.get("/api/health")
def health():
    """Health check endpoint."""
    model_version = None
    if MODEL_PATH.exists():
        try:
            import json
            model_version = json.loads(MODEL_PATH.read_text()).get("version")
        except Exception:
            pass
    return {
        "status": "healthy",
        "timestamp": pd.Timestamp.now("UTC").isoformat(),
        "predictions_loaded": _predictions_df is not None,
        "predictions_count": len(_predictions_df) if _predictions_df is not None else 0,
        "model_path_exists": MODEL_PATH.exists(),
        "model_version": model_version,
    }


# Load job registry once at module import for stats endpoint.
import json as _json
_JOB_REGISTRY_PATH = str(PROJECT_ROOT / "data" / "job_registry.json")
_LAST_JOB_PAIRS = 0
_LAST_JOB_RECORDS = 0
_LAST_JOB_OUTPUT = None
try:
    _REGISTRY = read_job_registry()
    _JOBS = _REGISTRY.get("jobs", [])
    # Daftar jobs sudah berurutan dari terbaru ke lama, jadi ambil yang pertama Completed
    for job in _JOBS:
        if job.get("status") == "Completed":
            _LAST_JOB_PAIRS = job.get("pairs_scored", 0) or 0
            _LAST_JOB_RECORDS = job.get("records_count", 0) or 0
            _LAST_JOB_OUTPUT = job.get("output_file")
            break
except Exception:
    _REGISTRY = None
    _JOBS = []


def _job_run_id(job):
    if not job:
        return None
    run_id = job.get("run_id")
    if run_id:
        return str(run_id)
    job_id = job.get("id")
    if job_id:
        return str(uuid.uuid5(uuid.NAMESPACE_URL, f"nexus-run:{job_id}"))
    return None


def _latest_completed_job():
    """Baca job Completed terbaru (utama: Supabase, fallback: lokal)."""
    try:
        now = datetime.now(timezone.utc).timestamp()
        cache_age = now - float(_LAST_JOB_CACHE.get("mtime_ns") or 0)
        if _LAST_JOB_CACHE.get("job") is not None and cache_age < 10:
            return _LAST_JOB_CACHE["job"]
        registry = read_job_registry()
        for job in registry.get("jobs", []):
            if job.get("status") == "Completed":
                if not job.get("run_id"):
                    derived = _job_run_id(job)
                    if derived:
                        job = {**job, "run_id": derived}
                _LAST_JOB_CACHE["mtime_ns"] = now
                _LAST_JOB_CACHE["job"] = job
                return job
        _LAST_JOB_CACHE["mtime_ns"] = now
        _LAST_JOB_CACHE["job"] = None
    except Exception:
        pass
    return None


def _load_last_run_predictions():
    """Muat hasil prediksi dari output run pipeline terakhir."""
    job = _latest_completed_job()
    output_file = job.get("output_file") if job else None
    if not output_file:
        output_file = _LAST_JOB_OUTPUT
    if not output_file:
        return None
    path = OUTPUT_DIR / output_file
    if not path.exists():
        return None
    try:
        mtime_ns = path.stat().st_mtime_ns
        cache_key = str(path)
        if _LAST_RUN_CACHE["key"] == cache_key and _LAST_RUN_CACHE["mtime_ns"] == mtime_ns and _LAST_RUN_CACHE["df"] is not None:
            return _LAST_RUN_CACHE["df"]
        df = pd.read_parquet(path)
        _LAST_RUN_CACHE["key"] = cache_key
        _LAST_RUN_CACHE["mtime_ns"] = mtime_ns
        _LAST_RUN_CACHE["df"] = df
        return df
    except Exception:
        return None


@app.get("/api/stats")
def stats():
    job = _latest_completed_job()
    last_pairs = (job.get("pairs_scored", 0) or 0) if job else _LAST_JOB_PAIRS
    last_records = (job.get("records_count", 0) or 0) if job else _LAST_JOB_RECORDS
    cache_key = f"stats:{(job or {}).get('job_id') or (job or {}).get('run_id') or 'none'}:{last_pairs}:{last_records}"
    cached = _api_cache_get(cache_key)
    if cached is not None:
        return JSONResponse(cached)

    df = _load_last_run_predictions()
    if df is None:
        df = get_predictions()
    if df is None:
        payload = {
            "total_pairs": last_pairs,
            "matches": 0,
            "review": 0,
            "non_matches": 0,
            "avg_probability": 0.0,
            "timestamp": pd.Timestamp.now("UTC").isoformat(),
            "last_run_pairs_scored": last_pairs,
            "last_run_records": last_records,
            "run_id": (job or {}).get("run_id"),
        }
        _api_cache_set(cache_key, payload, ttl=30)
        return JSONResponse(payload)

    decisions = df["decision"].value_counts()
    review_df = df[df["decision"] == "REVIEW"]
    review_total = int(decisions.get("REVIEW", 0))
    review_count = review_total
    review_already_decided = 0
    try:
        reviewed_keys = get_reviewed_pair_keys()
        if reviewed_keys and review_total > 0:
            review_count = int(sum(
                _gold_pair_key(l, r) not in reviewed_keys
                for l, r in zip(review_df["record_id_l"], review_df["record_id_r"])
            ))
            review_already_decided = review_total - review_count
    except Exception:
        pass

    avg_probability = df["match_probability"].mean()
    payload = {
        "total_pairs": len(df),
        "matches": int(decisions.get("MATCH", 0)),
        "review": review_count,
        "review_already_decided": review_already_decided,
        "non_matches": int(decisions.get("NON_MATCH", 0)),
        "avg_probability": float(avg_probability) if pd.notna(avg_probability) else 0.0,
        "timestamp": pd.Timestamp.now("UTC").isoformat(),
        "last_run_pairs_scored": last_pairs,
        "last_run_records": last_records,
        "run_id": (job or {}).get("run_id"),
    }
    _api_cache_set(cache_key, payload, ttl=45)
    return JSONResponse(payload)


def _compute_metrics_at_thresholds(gold_df, preds_df, thresholds):
    """Compute precision/recall/F1 at each threshold from merged gold+predictions."""
    history = []
    for thr in thresholds:
        pred_pos = preds_df['match_probability'] >= thr
        t_tp = int((pred_pos & (gold_df['label'] == 'match')).sum())
        t_fp = int((pred_pos & (gold_df['label'] == 'no_match')).sum())
        t_fn = int((~pred_pos & (gold_df['label'] == 'match')).sum())
        t_p = float(t_tp / (t_tp + t_fp)) if (t_tp + t_fp) else 0.0
        t_r = float(t_tp / (t_tp + t_fn)) if (t_tp + t_fn) else 0.0
        t_f1 = float(2 * t_p * t_r / (t_p + t_r)) if (t_p + t_r) else 0.0
        history.append({
            "label": f"thr {thr:.2f}",
            "threshold": thr,
            "precision": round(t_p, 4),
            "recall": round(t_r, 4),
            "f1": round(t_f1, 4),
        })
    return history


def _get_version_trend():
    """Build evaluation trend across saved model versions."""
    from src.model_lifecycle import list_versions, version_dir
    import json
    versions = list_versions()
    if not versions:
        return []
    trend = []
    for v in versions:
        vid = v["version"]
        ev_path = version_dir(vid) / "evaluation.json"
        if ev_path.exists():
            ev = json.loads(ev_path.read_text(encoding="utf-8"))
            trend.append({
                "version": vid,
                "created_at": v.get("created_at"),
                "decision_rates": ev.get("decision_rates", {}),
                "pairs_scored": v.get("pairs_scored"),
                "scope": v.get("scope"),
            })
    trend.sort(key=lambda x: x.get("created_at", ""))
    return trend


def _pair_key(record_id_l, record_id_r):
    left, right = sorted((str(record_id_l), str(record_id_r)))
    return f"{left}|{right}"


def _label_split(pair_key, override=None):
    """Deterministic 80/20 split; eval labels remain independent of train labels."""
    if override in {"train", "eval"}:
        return override, "manual"
    import hashlib
    bucket = int(hashlib.sha256(f"gold-label-v1:{pair_key}".encode()).hexdigest()[:8], 16) % 10
    return ("eval" if bucket < 2 else "train"), "hash_v1"


def _save_gold_label(record):
    """Upsert one active human label in Supabase; REVIEW is audit-only."""
    if record["decision"] not in {"MATCH", "NON_MATCH"}:
        return None
    pair_key = _pair_key(record["record_id_l"], record["record_id_r"])
    split, split_method = _label_split(pair_key, record.get("split"))
    left, right = sorted((str(record["record_id_l"]), str(record["record_id_r"])))
    try:
        from api.db import get_supabase_connection

        with get_supabase_connection() as conn:
            with conn:
                with conn.cursor() as cur:
                    cur.execute("""
                        UPDATE public.gold_labels
                        SET is_active = FALSE, updated_at = NOW()
                        WHERE pair_key = %s AND is_active
                    """, (pair_key,))
                    cur.execute("""
                        INSERT INTO public.gold_labels
                            (pair_key, record_id_l, record_id_r, label, source, reviewer,
                             reason, reviewed_at, model_version, prediction_at_decision,
                             split, split_method)
                        VALUES (%s,%s,%s,%s,%s,%s,%s,NOW(),%s,%s,%s,%s)
                        RETURNING label_id, split
                    """, (pair_key, left, right, record["decision"],
                          record.get("source", "review_ui"), record.get("reviewer"),
                          record.get("reason", ""), record.get("model_version"),
                          record.get("match_probability"), split, split_method))
                    label_id, actual_split = cur.fetchone()
        return {"label_id": str(label_id), "split": actual_split}
    except Exception as exc:
        # Hanya tabel yang belum dimigrasi (42P01) yang boleh jatuh ke fallback.
        # Error DB lain (koneksi, constraint, permission) tetap dilempar.
        if getattr(exc, "pgcode", None) != "42P01":
            raise
        return save_gold_label_to_supabase({
            **record,
            "label": record["decision"],
            "reviewer_note": record.get("reason", ""),
        })


def _load_holdout_gold_labels():
    """Return only independently held-out, active labels for evaluation."""
    try:
        from api.db import get_supabase_connection

        with get_supabase_connection() as conn:
            with conn.cursor() as cur:
                cur.execute("""
                    SELECT record_id_l, record_id_r, label
                    FROM public.gold_labels
                    WHERE is_active = TRUE AND split = 'eval'
                """)
                rows = cur.fetchall()
    except Exception:
        rows = []
    holdout_df = pd.DataFrame(rows, columns=["record_id_l", "record_id_r", "label"])
    if holdout_df.empty:
        return holdout_df
    pair_key = holdout_df.apply(
        lambda row: tuple(sorted((str(row["record_id_l"]), str(row["record_id_r"])))),
        axis=1,
    )
    return holdout_df.assign(_pair=pair_key).drop_duplicates("_pair").drop(columns="_pair")


def _normalize_eval_labels(frame):
    columns = ["record_id_l", "record_id_r", "label"]
    if frame is None or getattr(frame, "empty", True) or not set(columns).issubset(frame.columns):
        return pd.DataFrame(columns=columns)
    out = frame[columns].copy()
    out["record_id_l"] = out["record_id_l"].astype(str).str.strip()
    out["record_id_r"] = out["record_id_r"].astype(str).str.strip()
    out["label"] = out["label"].astype(str).str.lower().str.strip()
    out = out[out["label"].isin(["match", "no_match"])]
    return out[(out["record_id_l"] != "") & (out["record_id_r"] != "")]


def _load_evaluation_gold_labels():
    """Metrik hanya dari holdout aktif; file CSV lama bukan gold evaluasi."""
    holdout = _normalize_eval_labels(_load_holdout_gold_labels())
    if holdout.empty:
        return holdout, []
    return holdout, ["public.gold_labels (split=eval)"]


def _evaluation_entity_monitoring():
    """Monitoring operasional entity. BUKAN ground truth akurasi (precision/recall)."""
    try:
        from api.db import get_supabase_connection

        with get_supabase_connection() as conn:
            with conn.cursor() as cur:
                cur.execute("SELECT COUNT(*), COUNT(DISTINCT entity_id) FROM public.entity_map")
                entity_rows, entity_count = cur.fetchone()
                cur.execute("SELECT COUNT(*) FROM public.entity_membership")
                membership_rows = cur.fetchone()[0]
                cur.execute("SELECT COUNT(*) FROM public.master_customer_current")
                master_rows = cur.fetchone()[0]
        return {
            "entity_map_rows": int(entity_rows or 0),
            "entity_count": int(entity_count or 0),
            "entity_membership_rows": int(membership_rows or 0),
            "master_customer_rows": int(master_rows or 0),
            "note": "Monitoring operasional saja; bukan ground truth akurasi.",
        }
    except Exception:
        return {
            "entity_map_rows": 0,
            "entity_count": 0,
            "entity_membership_rows": 0,
            "master_customer_rows": 0,
            "note": "Monitoring entity tidak tersedia; bukan ground truth akurasi.",
        }


@app.get("/api/evaluation")
def evaluation_metrics(request: Request):
    require_api_key(request)
    version_trend = _get_version_trend()
    monitoring = _evaluation_entity_monitoring()

    preds_df = get_predictions()
    prediction_source = "active_predictions"
    if preds_df is None or preds_df.empty:
        if EVALUATION_PREDICTIONS_PATH.exists():
            try:
                preds_df = pd.read_csv(EVALUATION_PREDICTIONS_PATH, low_memory=False)
                prediction_source = EVALUATION_PREDICTIONS_PATH.name
            except Exception:
                preds_df = None

    if preds_df is None or preds_df.empty:
        return JSONResponse({
            "status": "unavailable",
            "detail": "Prediction belum tersedia.",
            "precision": None,
            "recall": None,
            "f1": None,
            "review_rate": None,
            "evaluation_samples": 0,
            "history": [],
            "version_trend": version_trend,
            "prediction_source": prediction_source,
            "monitoring": monitoring,
            "timestamp": pd.Timestamp.now("UTC").isoformat(),
        })

    if "decision" not in preds_df.columns and "match_probability" in preds_df.columns:
        preds_df = add_decision_dynamic(preds_df.copy(), MATCH_THRESHOLD, REVIEW_THRESHOLD)

    gold_df, gold_sources = _load_evaluation_gold_labels()
    if gold_df.empty:
        return JSONResponse({
            "status": "unavailable",
            "detail": "Gold labels belum tersedia.",
            "precision": None,
            "recall": None,
            "f1": None,
            "review_rate": float((preds_df["decision"] == "REVIEW").mean()) if "decision" in preds_df.columns else None,
            "evaluation_samples": 0,
            "holdout_samples": 0,
            "history": [],
            "version_trend": version_trend,
            "prediction_source": prediction_source,
            "gold_source": None,
            "monitoring": monitoring,
            "timestamp": pd.Timestamp.now("UTC").isoformat(),
        })

    try:
        required_pred = {"record_id_l", "record_id_r", "decision"}
        if not required_pred.issubset(preds_df.columns):
            missing = sorted(required_pred - set(preds_df.columns))
            raise ValueError(f"Kolom prediction hilang: {missing}")

        pred_cols = ["record_id_l", "record_id_r", "decision"]
        if "match_probability" in preds_df.columns:
            pred_cols.append("match_probability")
        pred_eval = preds_df[pred_cols].copy()
        pred_eval["record_id_l"] = pred_eval["record_id_l"].astype(str)
        pred_eval["record_id_r"] = pred_eval["record_id_r"].astype(str)

        gold_df = gold_df.assign(_pair=gold_df.apply(
            lambda row: tuple(sorted((row["record_id_l"], row["record_id_r"]))), axis=1
        ))
        pred_eval = pred_eval.assign(_pair=pred_eval.apply(
            lambda row: tuple(sorted((row["record_id_l"], row["record_id_r"]))), axis=1
        ))
        merged = pd.merge(gold_df, pred_eval, on="_pair", how="inner", suffixes=("_gold", "_pred"))
        if merged.empty:
            return JSONResponse({
                "status": "unavailable",
                "detail": "Tidak ada pasangan yang cocok antara gold labels dan prediction aktif.",
                "precision": None,
                "recall": None,
                "f1": None,
                "review_rate": float((preds_df["decision"] == "REVIEW").mean()) if "decision" in preds_df.columns else None,
                "evaluation_samples": 0,
                "history": [],
                "version_trend": version_trend,
                "prediction_source": prediction_source,
                "gold_source": " + ".join(gold_sources),
                "monitoring": monitoring,
                "timestamp": pd.Timestamp.now("UTC").isoformat(),
            })

        tp = int(((merged["decision"] == "MATCH") & (merged["label"] == "match")).sum())
        fp = int(((merged["decision"] == "MATCH") & (merged["label"] == "no_match")).sum())
        fn = int(((merged["decision"] != "MATCH") & (merged["label"] == "match")).sum())
        tn = int(((merged["decision"] != "MATCH") & (merged["label"] == "no_match")).sum())

        precision = float(tp / (tp + fp)) if (tp + fp) else 0.0
        recall = float(tp / (tp + fn)) if (tp + fn) else 0.0
        f1 = float(2 * precision * recall / (precision + recall)) if (precision + recall) else 0.0
        review_rate = float((preds_df["decision"] == "REVIEW").mean()) if "decision" in preds_df.columns else 0.0

        return JSONResponse({
            "status": "evaluated",
            "precision": round(precision, 6),
            "recall": round(recall, 6),
            "f1": round(f1, 6),
            "review_rate": round(review_rate, 6),
            "evaluation_samples": int(len(merged)),
            "holdout_samples": int(len(merged)),
            "training_pool_samples": None,
            "holdout_split": "public.gold_labels.split=eval" if any(
                "public.gold_labels" in source for source in gold_sources
            ) else " + ".join(gold_sources),
            "confusion_matrix": {"tp": tp, "fp": fp, "fn": fn, "tn": tn},
            "history": _compute_metrics_at_thresholds(
                merged, merged, [REVIEW_THRESHOLD, MATCH_THRESHOLD]
            ) if "match_probability" in merged.columns else [],
            "version_trend": version_trend,
            "prediction_source": prediction_source,
            "gold_source": "+".join(gold_sources),
            "monitoring": monitoring,
            "timestamp": pd.Timestamp.now("UTC").isoformat(),
        })
    except Exception as exc:
        logger.exception("Evaluation failed")
        return JSONResponse({
            "status": "error",
            "detail": str(exc),
            "precision": None,
            "recall": None,
            "f1": None,
            "review_rate": None,
            "evaluation_samples": 0,
            "history": [],
            "version_trend": version_trend,
            "prediction_source": prediction_source,
            "gold_source": "public.gold_labels (split=eval)",
            "monitoring": monitoring,
            "timestamp": pd.Timestamp.now("UTC").isoformat(),
        })


@app.get("/api/ml/health")
def ml_health(request: Request):
    require_api_key(request)
    latest = _safe_read_json(MODEL_PATH) or {}
    version = latest.get("version")
    model_dir = PROJECT_ROOT / "models" / version if version else None
    metadata = _safe_read_json(model_dir / "metadata.json") if model_dir else None
    thresholds = _safe_read_json(model_dir / "thresholds.json") if model_dir else None
    evaluation = _safe_read_json(OUTPUT_DIR / "evaluation_report.json") or {}
    try:
        current_eval = json.loads(evaluation_metrics(request).body)
    except Exception:
        current_eval = {"status": "unavailable", "evaluation_samples": 0}

    trained_at = (metadata or {}).get("created_at") or latest.get("created_at")
    age_days = None
    if trained_at:
        try:
            parsed = datetime.fromisoformat(str(trained_at).replace("Z", "+00:00"))
            if parsed.tzinfo is None:
                parsed = parsed.replace(tzinfo=timezone.utc)
            age_days = max(0, (datetime.now(timezone.utc) - parsed).total_seconds() / 86400)
        except (TypeError, ValueError):
            pass

    metrics = {
        key: current_eval.get(key)
        for key in ("precision", "recall", "f1", "evaluation_samples")
    }
    evidence = evaluation.get("decision", {}).get("gold_comparison", {})
    reviewed_pairs = evidence.get("reviewed_pairs")
    positives = evidence.get("positives")
    representative = bool(evidence) and reviewed_pairs >= 100 and positives >= 30

    alerts = []
    if current_eval.get("status") != "evaluated":
        alerts.append({"severity": "warning", "code": "evaluation_unavailable", "message": current_eval.get("detail", "Evaluasi gold belum tersedia.")})
    elif not representative:
        alerts.append({"severity": "warning", "code": "evaluation_limited", "message": "Metrik hanya indikasi: label gold terbatas/tidak representatif."})
    if not version:
        alerts.append({"severity": "critical", "code": "no_active_model", "message": "Model aktif belum tersedia."})
    if age_days is not None and age_days > 7:
        alerts.append({"severity": "warning", "code": "stale_model", "message": f"Model berumur {age_days:.1f} hari."})
    if metrics.get("recall") is not None and metrics["recall"] < 0.95:
        alerts.append({"severity": "critical", "code": "low_recall", "message": "Recall di bawah 0.95."})
    if metrics.get("precision") is not None and metrics["precision"] < 0.90:
        alerts.append({"severity": "warning", "code": "low_precision", "message": "Precision di bawah 0.90."})

    return JSONResponse({
        "status": "warning" if alerts else ("healthy" if version else "unavailable"),
        "model": {
            "version": version,
            "trained_at": trained_at,
            "age_days": round(age_days, 2) if age_days is not None else None,
            "input_rows": (metadata or {}).get("input_rows"),
            "pairs_scored": (metadata or {}).get("pairs_scored"),
            "runtime_seconds": (metadata or {}).get("runtime_seconds"),
            "splink_version": (metadata or {}).get("splink_version"),
        },
        "thresholds": thresholds or {},
        "metrics": metrics,
        "alerts": alerts,
        "evaluation_status": current_eval.get("status", "unavailable"),
        "evaluation_evidence": {
            "reviewed_pairs": reviewed_pairs,
            "positives": positives,
            "representative": representative,
            "caveat": evidence.get("note"),
        },
        "generated_at": datetime.now(timezone.utc).isoformat(),
    })


@app.get("/api/predictions")
def list_predictions(
    request: Request,
    decision: str = Query(None),
    q: str = Query(None),
    page: int = Query(1, ge=1),
    per_page: int = Query(50, ge=1, le=500),
    run_id: str = Query(None),
):
    require_api_key(request)
    decision = decision.upper() if isinstance(decision, str) else None
    q = q.strip() if isinstance(q, str) else None

    # Ikuti hasil run pipeline terakhir agar daftar prediksi tidak memakai arsip.
    df = _load_last_run_predictions()
    source = "last_run"
    if df is None:
        try:
            result = _fetch_predictions_page(
                decision=decision, q=q, page=page, per_page=per_page, run_id=run_id
            )
            if result is not None:
                return JSONResponse({
                    "pairs": result["rows"],
                    "total": result["total"],
                    "page": page,
                    "per_page": per_page,
                    "source": "supabase",
                    "run_id": run_id or result.get("run_id"),
                })
        except Exception as exc:
            logger.warning("Paginated predictions query failed, using in-memory data: %s", exc)

        df = get_predictions(run_id=run_id)
        if df is None:
            raise HTTPException(status_code=404, detail="No predictions found")
        source = _predictions_source or "unavailable"

    if decision:
        df = df[df["decision"].astype(str).str.upper() == decision]
    if q:
        mask = (
            df["record_id_l"].astype(str).str.contains(q, na=False, regex=False)
            | df["record_id_r"].astype(str).str.contains(q, na=False, regex=False)
        )
        df = df[mask]

    total = int(len(df))
    start = (page - 1) * per_page
    page_df = df.iloc[start:start + per_page]
    columns = [
        column for column in
        ("record_id_l", "record_id_r", "match_probability", "decision", "model_version")
        if column in page_df.columns
    ]
    return JSONResponse({
        "pairs": page_df[columns].to_dict("records"),
        "total": total,
        "page": page,
        "per_page": per_page,
        "source": source,
        "run_id": run_id,
    })


@app.get("/api/predictions/source")
def predictions_source(request: Request):
    require_api_key(request)
    return JSONResponse({
        "source": _predictions_source or "unavailable",
        "full_source": PREDICTIONS_FULL_SOURCE,
        "redis_configured": bool(REDIS_URL),
        "cache_ttl_seconds": PREDICTIONS_CACHE_TTL,
    })


@app.post("/api/predictions/refresh")
def refresh_predictions(request: Request):
    require_api_key(request)
    invalidate_predictions_cache()
    frame = get_predictions()
    return JSONResponse({
        "status": "refreshed",
        "rows": int(len(frame)) if frame is not None else 0,
        "source": _predictions_source or "unavailable",
    })


@app.get("/api/gold-labels")
def get_gold_labels(
    request: Request,
    split: str | None = Query(None),
    active: bool = Query(True),
):
    require_api_key(request)
    if split not in {None, "train", "eval"}:
        raise HTTPException(status_code=422, detail="split must be train or eval")
    try:
        from api.db import get_supabase_connection
        with get_supabase_connection() as conn:
            with conn.cursor() as cur:
                where = ["is_active = %s"]
                params = [active]
                if split:
                    where.append("split = %s")
                    params.append(split)
                cur.execute(f"""
                    SELECT label_id, pair_key, record_id_l, record_id_r, label, source,
                           reviewer, reason, reviewed_at, model_version,
                           prediction_at_decision, split, split_method, is_active
                    FROM public.gold_labels
                    WHERE {' AND '.join(where)}
                    ORDER BY reviewed_at DESC
                """, tuple(params))
                columns = [column[0] for column in cur.description]
                labels = [dict(zip(columns, row)) for row in cur.fetchall()]
    except Exception as error:
        raise HTTPException(status_code=503, detail="Gold label storage is unavailable") from error
    for row in labels:
        for key, value in row.items():
            if hasattr(value, "isoformat"):
                row[key] = value.isoformat()
            elif isinstance(value, uuid.UUID):
                row[key] = str(value)
    return JSONResponse({"status": "ok", "labels": labels, "total": len(labels)})


@app.post("/api/gold-labels")
def post_gold_label(data: dict, request: Request):
    user = require_api_key(request)
    decision = str(data.get("label") or data.get("decision") or "").upper()
    record_id_l = str(data.get("record_id_l") or "").strip()
    record_id_r = str(data.get("record_id_r") or "").strip()
    if decision not in {"MATCH", "NON_MATCH"}:
        raise HTTPException(status_code=422, detail="label must be MATCH or NON_MATCH")
    if not record_id_l or not record_id_r or record_id_l == record_id_r:
        raise HTTPException(status_code=422, detail="record_id_l and record_id_r must be different non-empty values")
    requested_split = data.get("split")
    if requested_split not in {None, "train", "eval"}:
        raise HTTPException(status_code=422, detail="split must be train or eval")
    source = str(data.get("source") or "api")
    if source not in {"review_ui", "import", "migration", "api"}:
        raise HTTPException(status_code=422, detail="source is not allowed")
    try:
        result = _save_gold_label({
            "record_id_l": record_id_l,
            "record_id_r": record_id_r,
            "decision": decision,
            "reviewer": user["id"],
            "reason": str(data.get("reason") or "").strip(),
            "source": source,
            "model_version": read_model_version(),
            "match_probability": clean_pair_probability(data.get("prediction_at_decision")),
            "split": requested_split,
        })
    except Exception as error:
        raise HTTPException(status_code=503, detail="Gold label storage is unavailable") from error
    return JSONResponse({"status": "saved", "gold_label": result})


@app.get("/api/pairs")
def pairs(
    request: Request,
    status: str = Query(None),
    page: int = Query(1, ge=1),
    per_page: int = Query(50, ge=1, le=100),
    run_id: str = Query(None),
):
    """Get pairs with optional status filter."""
    require_api_key(request)
    wanted = status.upper() if isinstance(status, str) else None

    # Review queue mengikuti hasil run pipeline terakhir, bukan arsip parquet/Supabase.
    df = _load_last_run_predictions()
    source = "last_run"
    if df is None:
        try:
            result = _fetch_predictions_page(
                decision=wanted,
                page=page,
                per_page=per_page,
                exclude_reviewed=(wanted == "REVIEW"),
                run_id=run_id,
            )
            if result is not None:
                return JSONResponse({
                    "pairs": [
                        {
                            "record_id_l": row["record_id_l"],
                            "record_id_r": row["record_id_r"],
                            "match_probability": row["match_probability"],
                            "decision": row["decision"],
                        }
                        for row in result["rows"]
                    ],
                    "total": result["total"],
                    "page": page,
                    "per_page": per_page,
                    "source": "supabase",
                    "run_id": run_id,
                })
        except Exception as exc:
            logger.warning("Paginated pairs query failed, using in-memory data: %s", exc)

        df = get_predictions(run_id=run_id)
        if df is None:
            raise HTTPException(status_code=404, detail="No predictions found")
        source = _predictions_source or "unavailable"

    reviewed_keys = get_reviewed_pair_keys()
    if wanted:
        df = df[df["decision"] == wanted].copy()
        if wanted == "REVIEW" and reviewed_keys and not df.empty:
            mask = df.apply(
                lambda r: _gold_pair_key(r["record_id_l"], r["record_id_r"]) not in reviewed_keys,
                axis=1,
            )
            df = df[mask]

    total = len(df)
    start = (page - 1) * per_page
    end = start + per_page
    df_page = df.iloc[start:end]
    return JSONResponse({
        "pairs": df_page[["record_id_l", "record_id_r", "match_probability", "decision"]].to_dict("records"),
        "total": total,
        "page": page,
        "per_page": per_page,
        "source": source,
        "run_id": run_id,
    })


@app.get("/api/search")
def search(request: Request, q: str = Query("", min_length=1)):
    """Search record by ID."""
    require_api_key(request)
    df = get_predictions()
    if df is None:
        raise HTTPException(status_code=404, detail="No predictions found")
    
    if not q:
        return JSONResponse({"results": []})
    
    mask = (
        df["record_id_l"].astype(str).str.contains(q, na=False, regex=False)
        | df["record_id_r"].astype(str).str.contains(q, na=False, regex=False)
    )
    results = df[mask].head(20)
    
    return JSONResponse({
        "results": [
            {
                "record_id_l": row["record_id_l"],
                "record_id_r": row["record_id_r"],
                "match_probability": float(row["match_probability"]),
                "decision": row["decision"]
            }
            for _, row in results.iterrows()
        ]
    })


@app.post("/api/batch-predict")
async def batch_predict(request: Request, file: UploadFile = File(...)):
    """
    Batch predict from CSV/Parquet file.
    Returns match predictions for all pairs in the file.
    """
    require_api_key(request)
    # Batasi ukuran file (maks 10MB)
    MAX_FILE_SIZE = 10 * 1024 * 1024
    content = await file.read()
    if len(content) > MAX_FILE_SIZE:
        raise HTTPException(status_code=400, detail="File terlalu besar. Maksimal 10MB.")

    # Save uploaded file
    with tempfile.NamedTemporaryFile(delete=False, suffix=Path(file.filename).suffix) as tmp:
        tmp.write(content)
        tmp_path = tmp.name
    
    try:
        # Load data
        if file.filename.endswith('.parquet'):
            df = pd.read_parquet(tmp_path)
        elif file.filename.endswith('.csv'):
            df = pd.read_csv(tmp_path)
        else:
            raise HTTPException(status_code=400, detail="Only CSV or Parquet files supported")
        
        # Validasi schema input
        required_cols = ['record_id', 'first_name', 'last_name']
        missing = [c for c in required_cols if c not in df.columns]
        if missing:
            raise HTTPException(status_code=400, detail=f"Missing required columns: {missing}")
        if df.empty:
            raise HTTPException(status_code=400, detail="File tidak memiliki baris data")
        
        # Return summary (actual prediction would require model loading)
        return JSONResponse({
            "status": "received",
            "records_count": len(df),
            "filename": file.filename,
            "message": "Data received. Run scripts/batch_predict.py for full pipeline."
        })
        
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))
    finally:
        os.unlink(tmp_path)


@app.post("/api/reload")
def reload(request: Request, scope: str = Query("full", pattern="^(sample|full)$")):
    """Reload predictions from disk."""
    require_api_key(request)
    global _predictions_df, _predictions_mtime
    prediction_path = PREDICTIONS_PATH if scope == "full" else (PROJECT_ROOT / "outputs" / "splink_predictions_sample.parquet")
    _predictions_df = pd.read_parquet(prediction_path) if prediction_path.exists() else None
    _predictions_mtime = prediction_path.stat().st_mtime_ns if prediction_path.exists() else None
    df = _predictions_df
    return JSONResponse({
        "status": "reloaded",
        "scope": scope,
        "predictions_count": len(df) if df is not None else 0
    })


@app.get("/api/model/info")
def model_info():

    import json
    if not MODEL_PATH.exists():
        return JSONResponse({
            "model_version": None,
            "status": "no_model"
        })
    
    with open(MODEL_PATH) as f:
        model_data = json.load(f)
    
    # models/latest.json memakai key "version" & "created_at"; model run
    # menyimpan threshold di models/<version>/thresholds.json
    version = model_data.get("version") or model_data.get("model_version")
    thresholds_path = Path(model_data.get("path", "")) / "thresholds.json"
    thresholds = {}
    if thresholds_path.exists():
        try:
            thresholds = json.loads(thresholds_path.read_text())
        except Exception:
            pass

    return JSONResponse({
        "model_version": version,
        "created_at": model_data.get("created_at"),
        "trained_at": model_data.get("trained_at") or model_data.get("created_at"),
        "threshold_match": thresholds.get("match_threshold", model_data.get("threshold_match", 0.84)),
        "threshold_review": thresholds.get("review_threshold", model_data.get("threshold_review", 0.35)),
        "status": "loaded"
    })


@app.get("/api/model/versions")
def model_versions(request: Request):
    """Daftar semua versi model yang tersimpan di models/<version>/."""
    require_api_key(request)
    from src.model_lifecycle import list_versions
    return JSONResponse(list_versions())


def _retrain_status_path() -> Path:
    # Hitung saat dipanggil agar selalu mengikuti OUTPUT_DIR aktif (bukan konstanta
    # module-level yang bisa salah arah saat OUTPUT_DIR diganti).
    return OUTPUT_DIR / "retrain_status.json"


def _write_retrain_status(payload: dict) -> None:
    path = _retrain_status_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(payload, indent=2, default=str), encoding="utf-8")
    os.replace(tmp, path)


def _read_retrain_status() -> dict:
    path = _retrain_status_path()
    if not path.exists():
        return {"status": "idle"}
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return {"status": "unknown", "detail": "Status retrain tidak bisa dibaca."}


def _retrain_process_alive(pid) -> bool:
    """True kalau pid masih hidup; False kalau mati atau tidak valid."""
    try:
        pid = int(pid)
    except (TypeError, ValueError):
        return False
    if pid <= 0:
        return False
    try:
        os.kill(pid, 0)
    except PermissionError:
        # Proses ada tapi tidak boleh diakses -> anggap hidup.
        return True
    except OSError:
        return False
    return True


def _retrain_running_state(status: dict) -> tuple[bool, dict]:
    """(running, status). Menandai stale kalau status 'running' tapi pid sudah mati."""
    status = dict(status or {})
    if status.get("status") == "running" and not _retrain_process_alive(status.get("pid")):
        status["status"] = "stale"
        status["error"] = status.get("error") or "Proses retrain sudah mati (status basi)."
    running = bool(pipeline_locked()) or status.get("status") == "running"
    return running, status


@app.post("/api/model/retrain")
def model_retrain(request: Request, payload: dict = None):
    """Jalankan retraining pipeline (src.run_all) sebagai proses background."""
    require_api_key(request)
    payload = payload or {}
    reuse_model = payload.get("reuse_model")  # path model lama atau None
    skip_blocking_benchmark = payload.get("skip_blocking_benchmark", False)

    if pipeline_locked():
        return JSONResponse({
            "status": "locked",
            "detail": "Pipeline sedang berjalan, tunggu sampai selesai.",
        }, status_code=409)

    try:
        # run_all is full by default; its --full flag is internal to that module.
        args = [sys.executable, "-u", "-m", "src.run_all"]
        if reuse_model:
            args += ["--reuse-model", str(reuse_model)]
        if skip_blocking_benchmark:
            args.append("--skip-blocking-benchmark")

        started_at = datetime.now(timezone.utc).isoformat()
        process = subprocess.Popen(
            args,
            cwd=str(PROJECT_ROOT),
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            env={**os.environ, "PYTHONIOENCODING": "utf-8:replace"},
        )

        log_path = OUTPUT_DIR / "retrain.log"
        log_path.parent.mkdir(parents=True, exist_ok=True)
        with open(log_path, "wb") as log_fh:
            log_fh.write(b"Retrain dimulai pada " + started_at.encode() + b"\n\n")
        _write_retrain_status({
            "status": "running",
            "started_at": started_at,
            "finished_at": None,
            "pid": process.pid,
            "log_path": str(log_path),
            "version": None,
            "error": None,
        })
        _start_tailer(log_path, process, started_at=started_at)

        return JSONResponse({
            "status": "started",
            "log": str(log_path),
            "pid": process.pid,
            "started_at": started_at,
        })
    except Exception as exc:
        _write_retrain_status({
            "status": "failed",
            "started_at": datetime.now(timezone.utc).isoformat(),
            "finished_at": datetime.now(timezone.utc).isoformat(),
            "version": None,
            "error": str(exc),
        })
        raise HTTPException(status_code=500, detail=f"Failed to start retrain: {exc}")


@app.get("/api/model/retrain/log")
def retrain_log(request: Request, offset: int = 0):
    """Sisa log retrain sejak offset byte, untuk polling UI."""
    require_api_key(request)
    log_path = OUTPUT_DIR / "retrain.log"
    status = _read_retrain_status()
    running, status = _retrain_running_state(status)
    if not log_path.exists():
        return JSONResponse({"text": "", "size": 0, "running": False, "status": status})
    data = log_path.read_bytes()
    chunk = data[max(0, offset):].decode("utf-8", errors="replace")
    return JSONResponse({"text": chunk, "size": len(data), "running": running, "status": status})


@app.get("/api/model/retrain/status")
def retrain_status(request: Request):
    """Status retrain terakhir untuk polling UI."""
    require_api_key(request)
    status = _read_retrain_status()
    running, status = _retrain_running_state(status)
    status["running"] = running
    return JSONResponse(status)


@app.post("/api/model/rollback")
def model_rollback(payload: dict, request: Request):
    """Pindahkan pointer latest.json ke versi target."""
    require_api_key(request)
    version = payload.get("version")
    if not version or not isinstance(version, str):
        raise HTTPException(status_code=422, detail="Field 'version' wajib diisi.")
    from src.model_lifecycle import version_dir
    target = version_dir(version)
    meta_file = target / "metadata.json"
    if not meta_file.exists():
        raise HTTPException(status_code=404, detail=f"Model version tidak ditemukan: {version}")
    previous_version = None
    if MODEL_PATH.exists():
        try:
            previous_version = json.loads(MODEL_PATH.read_text(encoding="utf-8")).get("version")
        except Exception:
            pass
    MODEL_PATH.parent.mkdir(parents=True, exist_ok=True)
    # Gunakan created_at dari metadata versi asli, jangan overwriten dengan waktu sekarang
    new_created_at = datetime.now(timezone.utc).isoformat()
    if meta_file.exists():
        try:
            vmeta = json.loads(meta_file.read_text(encoding="utf-8"))
            if vmeta.get("created_at"):
                new_created_at = vmeta["created_at"]
        except Exception:
            pass
    global _predictions_df, _predictions_mtime
    _predictions_df = None  # Invalidate predictions cache after rollback
    _predictions_mtime = None
    MODEL_PATH.write_text(json.dumps({
        "version": version,
        "path": str(target),
        "created_at": new_created_at,
        "rolled_back_from": previous_version,
    }, indent=2), encoding="utf-8")
    return JSONResponse({
        "status": "ok",
        "version": version,
        "previous_version": previous_version,
    })


def _start_tailer(log_path: Path, process, started_at: str | None = None):
    def tail():
        global _predictions_df, _predictions_mtime
        _predictions_df = None  # Invalidate predictions cache after retrain
        _predictions_mtime = None
        status = "failed"
        error = None
        version = None
        try:
            with open(log_path, "ab") as log_fh:
                while True:
                    line = process.stdout.readline()
                    if not line:
                        break
                    log_fh.write(line)
                    log_fh.flush()
            try:
                return_code = process.wait(timeout=3600)
            except Exception as exc:
                process.kill()
                return_code = 1
                error = f"Retrain timeout/terhenti: {exc}"

            if return_code == 0:
                try:
                    from src.model_lifecycle import list_versions

                    versions = list_versions()
                    latest_full = next(
                        (v for v in versions if v.get("scope") == "full" and v.get("complete")),
                        None,
                    )
                    if latest_full:
                        status = "completed"
                        version = latest_full.get("version")
                    else:
                        status = "failed"
                        error = "Pipeline selesai, tetapi tidak ada model full yang lengkap."
                except Exception as exc:
                    status = "failed"
                    error = f"Gagal memverifikasi model baru: {exc}"
            else:
                status = "failed"
                if error is None:
                    error = f"Pipeline gagal (exit code {return_code}). Cek retrain.log."
        except Exception as exc:
            status = "failed"
            error = str(exc)
        finally:
            finished_at = datetime.now(timezone.utc).isoformat()
            _write_retrain_status({
                "status": status,
                "started_at": started_at or finished_at,
                "finished_at": finished_at,
                "pid": getattr(process, "pid", None),
                "log_path": str(log_path),
                "version": version,
                "error": error,
            })

    threading.Thread(target=tail, daemon=True).start()


@app.get("/api/download")
def download_csv(request: Request):
    """Download predictions as CSV file."""
    require_api_key(request)
    df = get_predictions()
    if df is None:
        raise HTTPException(status_code=404, detail="No predictions found")
    if "decision" not in df.columns and "match_probability" in df.columns:
        df = df.copy()
        df["decision"] = df["match_probability"].apply(
            lambda p: "MATCH" if p >= MATCH_THRESHOLD
            else ("REVIEW" if p >= REVIEW_THRESHOLD else "NON_MATCH")
        )
    def csv_stream():
        for index, start in enumerate(range(0, len(df), 5000)):
            chunk = df.iloc[start:start + 5000]
            yield chunk.to_csv(index=False, header=index == 0).encode("utf-8")

    return StreamingResponse(
        csv_stream(),
        media_type="text/csv",
        headers={"Content-Disposition": "attachment; filename=splink_predictions.csv"},
    )


@app.post("/api/save-outputs")
def save_outputs(data: dict, request: Request):
    """Persist posted records to a NEW table (never the source tables)."""
    require_api_key(request)
    records = data.get("records")
    if not records:
        raise HTTPException(status_code=400, detail="records is empty")
    table = data.get("table", "splink_data.dedup_outputs")
    if not table.replace("_", "").replace(".", "").isalnum():
        raise HTTPException(status_code=400, detail="invalid table name")
    try:
        n = save_to_database(pd.DataFrame(records), table)
    except Exception as e:
        status = 409 if type(e).__name__ == "UniqueViolation" else 500
        raise HTTPException(status_code=status, detail=f"{type(e).__name__}: {e}")
    return JSONResponse({"status": "success", "table": table, "rows": n})


@app.post("/api/model/thresholds")
async def save_model_thresholds(request: Request):
    """Simpan threshold_match dan threshold_review ke model aktif."""
    require_api_key(request)
    body = {}
    try:
        body = await request.json()
    except Exception:
        raise HTTPException(status_code=400, detail="Invalid JSON body")
    threshold_match = body.get("threshold_match")
    threshold_review = body.get("threshold_review")
    if threshold_match is None or threshold_review is None:
        raise HTTPException(status_code=400, detail="threshold_match and threshold_review are required")
    if not (0 <= float(threshold_match) <= 1) or not (0 <= float(threshold_review) <= 1):
        raise HTTPException(status_code=400, detail="thresholds must be between 0 and 1")
    if float(threshold_review) > float(threshold_match):
        raise HTTPException(status_code=400, detail="threshold_review must be <= threshold_match")

    if not MODEL_PATH.exists():
        raise HTTPException(status_code=404, detail="No active model found")

    try:
        model_data = json.loads(MODEL_PATH.read_text())
    except Exception:
        model_data = {}

    model_dir = Path(model_data.get("path", "")) if model_data.get("path") else None
    if model_dir is None or not model_dir.exists():
        version = model_data.get("version") or model_data.get("model_version")
        if version:
            model_dir = Path(__file__).parent.parent / "models" / str(version)
    if model_dir is None or not model_dir.exists():
        raise HTTPException(status_code=404, detail="Active model directory not found")

    thresholds_path = model_dir / "thresholds.json"
    thresholds = {}
    if thresholds_path.exists():
        try:
            thresholds = json.loads(thresholds_path.read_text())
        except Exception:
            thresholds = {}
    thresholds["match_threshold"] = float(threshold_match)
    thresholds["review_threshold"] = float(threshold_review)
    thresholds_path.write_text(json.dumps(thresholds, indent=2))

    model_data["threshold_match"] = float(threshold_match)
    model_data["threshold_review"] = float(threshold_review)
    model_data["updated_at"] = datetime.now(timezone.utc).isoformat()
    MODEL_PATH.write_text(json.dumps(model_data, indent=2))

    invalidate_api_cache(("model:", "stats:"))
    return JSONResponse({"status": "saved", "threshold_match": float(threshold_match), "threshold_review": float(threshold_review)})


DASHBOARD_DIST = PROJECT_ROOT / "nexus-data-intelligence-live" / "dist"
if DASHBOARD_DIST.exists():
    assets_dir = DASHBOARD_DIST / "assets"
    if assets_dir.exists():
        app.mount("/assets", StaticFiles(directory=assets_dir), name="dashboard-assets")

    @app.get("/{full_path:path}", include_in_schema=False)
    def serve_dashboard(full_path: str):
        if (
            full_path == "api" or full_path.startswith("api/")
            or full_path == "health" or full_path.startswith("health/")
            or full_path in {"docs", "redoc", "openapi.json"}
        ):
            raise HTTPException(status_code=404, detail="Not found")
        candidate = (DASHBOARD_DIST / full_path).resolve()
        dist_root = DASHBOARD_DIST.resolve()
        if full_path and candidate.is_file() and dist_root in candidate.parents:
            return FileResponse(candidate)
        index = DASHBOARD_DIST / "index.html"
        if index.exists():
            return FileResponse(index)
        raise HTTPException(status_code=404, detail="Dashboard build not found")


if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host="127.0.0.1", port=8000)