"""Direct contract tests for the Nexus FastAPI integration."""

import os
import json
import asyncio
import io
from contextlib import contextmanager

import pandas as pd
import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient
from starlette.requests import Request

os.environ["DEDUP_API_KEY"] = "nexus-test-key"

import api.app as nexus_api


def authorized_request():
    scope = {
        "type": "http",
        "method": "GET",
        "path": "/",
        "headers": [],
        "query_string": b"",
        "scheme": "http",
        "server": ("testserver", 80),
        "client": ("testclient", 123),
        "state": {
            "authenticated_user": {
                "id": "fc0a1279-2a54-48e9-8581-6a8cc79cc91e",
            },
        },
    }
    return Request(scope)


def test_nexus_health_contract():
    health = nexus_api.health()
    assert health["status"] == "healthy"


def test_data_quality_reads_shape_from_profiling_summary(monkeypatch, tmp_path):
    output_dir = tmp_path / "outputs"
    output_dir.mkdir()
    (output_dir / "profiling_summary.json").write_text(
        json.dumps({"shape": {"rows": 12, "columns": 4}}), encoding="utf-8"
    )
    monkeypatch.setattr(nexus_api, "OUTPUT_DIR", output_dir)

    body = json.loads(nexus_api.data_quality(authorized_request()).body)

    assert body["summary"]["rows"] == 12
    assert body["summary"]["columns"] == 4
    assert body["status"] == "ok"


def test_pipeline_health_marks_dead_retrain_as_stale(monkeypatch, tmp_path):
    output_dir = tmp_path / "outputs"
    output_dir.mkdir()
    (output_dir / "retrain_status.json").write_text(
        json.dumps({"status": "running", "pid": 999999, "started_at": "2026-01-01T00:00:00+00:00"}),
        encoding="utf-8",
    )
    monkeypatch.setattr(nexus_api, "OUTPUT_DIR", output_dir)
    monkeypatch.setattr(nexus_api, "PREDICTIONS_PATH", output_dir / "splink_predictions.parquet")
    monkeypatch.setattr(nexus_api, "_latest_completed_job", lambda: None)

    body = json.loads(nexus_api.pipeline_health(authorized_request()).body)

    assert body["retrain"]["status"] == "stale"
    assert body["last_error"] == "Retrain status is stale; recorded process is not running."


def test_nexus_pair_detail_contract(monkeypatch):
    import pandas as pd

    monkeypatch.setattr(nexus_api, "get_predictions", lambda: pd.DataFrame([{
        "record_id_l": "rec_053171", "record_id_r": "rec_069559",
        "match_probability": 0.92, "match_weight": 8.5, "decision": "MATCH",
        "gamma_name": 2, "gamma_contact": 1, "gamma_location": 0, "gamma_dob": 1,
    }]))
    monkeypatch.setattr(nexus_api, "get_customers", lambda: pd.DataFrame([
        {"record_id": "rec_053171", "first_name_std": "Ari", "last_name_std": "W",
         "dob_std": "1990-01-01", "address_std": "Jl. A", "email_std": "a@b.c",
         "phone_std": "08123"},
        {"record_id": "rec_069559", "first_name_std": "Ari", "last_name_std": "W",
         "dob_std": "1990-01-01", "address_std": "Jl. A", "email_std": "a@b.c",
         "phone_std": "08123"},
    ]))
    pair = nexus_api.pair_detail(
        "rec_053171",
        "rec_069559",
        authorized_request(),
    )
    body = json.loads(pair.body)
    assert body["record_a"]
    assert body["record_b"]
    assert "match_probability" in body


def test_nexus_reload_contract():
    reload = nexus_api.reload(authorized_request(), scope="full")
    assert reload.status_code == 200
    body = json.loads(reload.body)
    assert body["scope"] == "full"
    assert body["predictions_count"] >= 0


def test_nexus_review_decision_validation():
    with pytest.raises(HTTPException) as error:
        nexus_api.pair_decision(
            "rec_053171",
            "rec_069559",
            {"decision": "INVALID"},
            authorized_request(),
            scope="full",
        )
    assert error.value.status_code == 422


def test_nexus_pair_requires_authenticated_user():
    request = Request({
        "type": "http",
        "method": "GET",
        "path": "/",
        "headers": [],
        "query_string": b"",
        "scheme": "http",
        "server": ("testserver", 80),
        "client": ("testclient", 123),
    })
    with pytest.raises(HTTPException) as error:
        nexus_api.pair_detail("rec_053171", "rec_069559", request)
    assert error.value.status_code == 401


def test_nexus_pairs_and_search_require_authenticated_user_and_search_literal_ids(monkeypatch):
    unauthorized = Request({
        "type": "http",
        "method": "GET",
        "path": "/",
        "headers": [],
        "query_string": b"",
        "scheme": "http",
        "server": ("testserver", 80),
        "client": ("testclient", 123),
    })
    monkeypatch.setattr(
        nexus_api,
        "get_predictions",
        lambda: pytest.fail("prediction data must not be read before authorization"),
    )
    with pytest.raises(HTTPException) as pairs_error:
        nexus_api.pairs(unauthorized)
    with pytest.raises(HTTPException) as search_error:
        nexus_api.search(unauthorized, q="rec")
    assert pairs_error.value.status_code == 401
    assert search_error.value.status_code == 401

    import pandas as pd

    monkeypatch.setattr(
        nexus_api,
        "get_predictions",
        lambda: pd.DataFrame([
            {
                "record_id_l": "rec.1",
                "record_id_r": "other",
                "match_probability": 0.9,
                "decision": "MATCH",
            },
            {
                "record_id_l": "recX1",
                "record_id_r": "other-2",
                "match_probability": 0.8,
                "decision": "REVIEW",
            },
        ]),
    )
    search = json.loads(nexus_api.search(authorized_request(), q="rec.1").body)
    assert len(search["results"]) == 1
    assert search["results"][0]["record_id_l"] == "rec.1"


def test_nexus_api_rejects_shared_api_key():
    response = TestClient(nexus_api.app).get(
        "/api/reviews/summary",
        headers={"X-API-Key": "nexus-test-key"},
    )
    assert response.status_code == 401


def test_nexus_api_accepts_allowlisted_supabase_user(monkeypatch):
    user_id = "fc0a1279-2a54-48e9-8581-6a8cc79cc91e"
    monkeypatch.setenv("NEXUS_ALLOWED_USER_IDS", user_id)
    monkeypatch.setenv("SUPABASE_URL", "https://example.supabase.co")
    monkeypatch.setenv("SUPABASE_PUBLISHABLE_KEY", "test-publishable-key")
    monkeypatch.setattr(
        nexus_api,
        "verify_supabase_access_token",
        lambda token: {"id": user_id},
    )
    monkeypatch.setattr(
        nexus_api,
        "query_review_audit",
        lambda sql, parameters=(): [{
            "reviewed_today": 0,
            "agreement_rate": None,
            "total_decisions": 0,
            "matches": 0,
            "substantive_decisions": 0,
            "last_reviewed_at": None,
        }],
    )

    response = TestClient(nexus_api.app).get(
        "/api/reviews/summary",
        headers={"Authorization": "Bearer test-access-token"},
    )
    assert response.status_code == 200


def test_nexus_api_rejects_supabase_user_outside_allowlist(monkeypatch):
    monkeypatch.setenv(
        "NEXUS_ALLOWED_USER_IDS",
        "fc0a1279-2a54-48e9-8581-6a8cc79cc91e",
    )
    monkeypatch.setenv("SUPABASE_URL", "https://example.supabase.co")
    monkeypatch.setenv("SUPABASE_PUBLISHABLE_KEY", "test-publishable-key")
    monkeypatch.setattr(
        nexus_api,
        "verify_supabase_access_token",
        lambda token: {"id": "c0b04c79-71d3-4f37-91af-bc3849fc311c"},
    )

    response = TestClient(nexus_api.app).get(
        "/api/reviews/summary",
        headers={"Authorization": "Bearer test-access-token"},
    )
    assert response.status_code == 403


def test_nexus_api_fails_closed_without_supabase_credentials(monkeypatch):
    monkeypatch.setenv(
        "NEXUS_ALLOWED_USER_IDS",
        "fc0a1279-2a54-48e9-8581-6a8cc79cc91e",
    )
    monkeypatch.delenv("SUPABASE_URL", raising=False)
    monkeypatch.delenv("SUPABASE_PUBLISHABLE_KEY", raising=False)
    monkeypatch.delenv("SUPABASE_ANON_KEY", raising=False)

    response = TestClient(nexus_api.app).get(
        "/api/reviews/summary",
        headers={"Authorization": "Bearer test-access-token"},
    )
    assert response.status_code == 503


def test_nexus_local_development_auth_bypass_is_loopback_only(monkeypatch):
    monkeypatch.setenv("NEXUS_LOCAL_DEV_AUTH", "true")
    monkeypatch.delenv("NEXUS_ALLOWED_USER_IDS", raising=False)

    local_client = TestClient(nexus_api.app, client=("127.0.0.1", 12345))
    local_response = local_client.get("/api/jobs")
    remote_client = TestClient(nexus_api.app, client=("192.0.2.10", 12345))
    remote_response = remote_client.get("/api/jobs")

    assert local_response.status_code == 200
    assert remote_response.status_code == 401


def test_nexus_local_development_auth_bypass_is_disabled_by_default(monkeypatch):
    monkeypatch.delenv("NEXUS_LOCAL_DEV_AUTH", raising=False)
    monkeypatch.delenv("NEXUS_ALLOWED_USER_IDS", raising=False)

    response = TestClient(
        nexus_api.app,
        client=("127.0.0.1", 12345),
    ).get("/api/reviews/summary")

    assert response.status_code == 401


def test_nexus_activity_trend_aggregates_jobs_by_day(tmp_path, monkeypatch):
    from datetime import datetime, timedelta, timezone

    today = datetime.now(timezone.utc).date()
    monkeypatch.setattr(nexus_api, "JOB_REGISTRY_PATH", tmp_path / "jobs.json")
    monkeypatch.setattr(nexus_api, "OUTPUT_DIR", tmp_path)
    monkeypatch.setattr(nexus_api, "query_review_audit", lambda sql, parameters=(): [])
    monkeypatch.setattr(nexus_api, "read_job_registry", lambda: json.loads((tmp_path / "jobs.json").read_text(encoding="utf-8")))
    (tmp_path / "incremental_history.jsonl").write_text(
        json.dumps({"timestamp": today.isoformat(), "rows": 8}) + "\n",
        encoding="utf-8",
    )
    (tmp_path / "jobs.json").write_text(json.dumps({"jobs": [
        {"created_at": today.isoformat(), "records_count": 12, "status": "Completed"},
        {"created_at": (today - timedelta(days=40)).isoformat(), "records_count": 999},
    ]}), encoding="utf-8")

    body = json.loads(nexus_api.activity_trend(authorized_request(), days=3).body)
    assert [row["date"] for row in body["trend"]] == [
        (today - timedelta(days=offset)).isoformat() for offset in (2, 1, 0)
    ]
    assert body["trend"][-1]["processed"] == 20
    assert body["trend"][-1]["runs"] == 2
    assert body["total_processed"] == 20


def test_nexus_output_destinations_crud(tmp_path, monkeypatch):
    monkeypatch.setattr(
        nexus_api, "OUTPUT_DESTINATIONS_PATH", tmp_path / "destinations.json"
    )
    initial = json.loads(nexus_api.list_output_destinations(authorized_request()).body)
    assert [item["id"] for item in initial["destinations"]] == [
        "local_parquet", "supabase_default"
    ]

    created = json.loads(nexus_api.create_output_destination({
        "name": "warehouse",
        "type": "supabase",
        "config": {"table": "public.dedup_outputs"},
    }, authorized_request()).body)
    assert created["destination"]["id"] == "warehouse"

    listed = json.loads(nexus_api.list_output_destinations(authorized_request()).body)
    assert listed["total"] == 3

    deleted = json.loads(nexus_api.delete_output_destination(
        "warehouse", authorized_request()
    ).body)
    assert deleted["deleted"] == "warehouse"
    with pytest.raises(HTTPException) as error:
        nexus_api.delete_output_destination("local_parquet", authorized_request())
    assert error.value.status_code == 409


def test_nexus_output_destination_rejects_invalid_config(tmp_path, monkeypatch):
    monkeypatch.setattr(
        nexus_api, "OUTPUT_DESTINATIONS_PATH", tmp_path / "destinations.json"
    )
    with pytest.raises(HTTPException) as error:
        nexus_api.create_output_destination({
            "name": "web", "type": "webhook", "config": {},
        }, authorized_request())
    assert error.value.status_code == 422


def test_nexus_output_destination_rejects_unsupported_type():
    with pytest.raises(HTTPException) as error:
        nexus_api.create_output_destination(
            {
                "name": "External webhook",
                "type": "webhook",
                "config": {"url": "https://example.test/outputs"},
            },
            authorized_request(),
        )

    assert error.value.status_code == 422


def test_nexus_create_job_rejects_unregistered_engine_before_lookup():
    with pytest.raises(HTTPException) as error:
        nexus_api.create_job(
            authorized_request(),
            {"dataset_id": "missing", "engine_id": "custom-engine"},
        )

    assert error.value.status_code == 422
    assert "engine_id" in error.value.detail


def test_nexus_create_job_rejects_unregistered_destination_before_lookup():
    with pytest.raises(HTTPException) as error:
        nexus_api.create_job(
            authorized_request(),
            {
                "dataset_id": "missing",
                "engine_id": "splink_duckdb",
                "output_destination_id": "unregistered",
            },
        )

    assert error.value.status_code == 422
    assert "output_destination_id" in error.value.detail


def test_nexus_local_job_output_is_saved_per_job(tmp_path, monkeypatch):
    import pandas as pd

    monkeypatch.setattr(nexus_api, "OUTPUT_DIR", tmp_path)
    frame = pd.DataFrame([{
        "record_id_l": "left-1",
        "record_id_r": "right-1",
        "match_probability": 0.9,
        "decision": "MATCH",
    }])

    output = nexus_api.write_job_output(
        frame,
        "RUN-TEST-1",
        {
            "id": "local_parquet",
            "name": "Local Parquet",
            "type": "local",
            "config": {},
        },
    )

    assert output["destination_id"] == "local_parquet"
    assert output["file"] == "jobs/RUN-TEST-1/splink_predictions.parquet"
    assert pd.read_parquet(tmp_path / output["file"]).equals(frame)


def test_nexus_supabase_job_output_persists_pair_rows(monkeypatch):
    import pandas as pd
    from contextlib import contextmanager

    pair_id = "fc0a1279-2a54-48e9-8581-6a8cc79cc91e"
    captured = {}

    class FakeCursor:
        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

        def execute(self, query, parameters=None):
            captured["query"] = query
            captured["parameters"] = parameters

        def fetchone(self):
            return (pair_id,)

    class FakeConnection:
        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

        def cursor(self):
            return FakeCursor()

    @contextmanager
    def fake_connection():
        yield FakeConnection()

    import api.db

    monkeypatch.setattr(api.db, "get_supabase_connection", fake_connection)
    count = nexus_api.persist_predictions_to_supabase(pd.DataFrame([{
        "record_id_l": "left-1",
        "record_id_r": "right-1",
        "match_probability": 0.9,
        "match_weight": 4.5,
        "decision": "MATCH",
    }]))

    assert count == 1
    assert "public.dedup_outputs" in captured["query"]
    assert captured["parameters"] == (
        "left-1", "right-1", 0.9, 4.5, "MATCH", nexus_api.read_model_version()
    )


def test_nexus_job_results_read_the_requested_job_artifact(tmp_path, monkeypatch):
    import pandas as pd

    output_dir = tmp_path / "outputs"
    artifact_dir = output_dir / "jobs" / "RUN-TEST-1"
    artifact_dir.mkdir(parents=True)
    artifact = artifact_dir / "splink_predictions.parquet"
    pd.DataFrame([{
        "record_id_l": "job-left",
        "record_id_r": "job-right",
        "match_probability": 0.93,
        "decision": "MATCH",
    }]).to_parquet(artifact, index=False)
    registry_path = tmp_path / "jobs.json"
    registry_path.write_text(json.dumps({"jobs": [{
        "id": "RUN-TEST-1",
        "status": "Completed",
        "output_file": "jobs/RUN-TEST-1/splink_predictions.parquet",
    }]}), encoding="utf-8")
    monkeypatch.setattr(nexus_api, "OUTPUT_DIR", output_dir)
    monkeypatch.setattr(nexus_api, "JOB_REGISTRY_PATH", registry_path)
    monkeypatch.setattr(nexus_api, "read_job_registry", lambda: json.loads(registry_path.read_text(encoding="utf-8")))
    monkeypatch.setattr(
        nexus_api,
        "get_predictions",
        lambda: pytest.fail("job results must use their own persisted artifact"),
    )

    response = nexus_api.get_job_results(
        "RUN-TEST-1",
        authorized_request(),
    )
    body = json.loads(response.body)

    assert body["pairs"][0]["record_id_l"] == "job-left"
    assert body["pairs"][0]["record_id_r"] == "job-right"


def test_nexus_database_connection_profile_encrypts_password_and_hides_secrets(
    tmp_path, monkeypatch
):
    from cryptography.fernet import Fernet

    profile_path = tmp_path / "connections.json"
    monkeypatch.setattr(nexus_api, "CONNECTION_PROFILES_PATH", profile_path)
    monkeypatch.setenv("NEXUS_DATABASE_ALLOWED_HOSTS", "db.example.test")
    monkeypatch.setenv(
        "NEXUS_CONNECTION_ENCRYPTION_KEY",
        Fernet.generate_key().decode("ascii"),
    )

    response = nexus_api.create_database_connection(
        {
            "name": "Warehouse",
            "host": "db.example.test",
            "port": 5432,
            "database": "analytics",
            "username": "nexus",
            "password": "do-not-store-plaintext",
        },
        authorized_request(),
    )
    saved = json.loads(response.body)["connection"]
    serialized = profile_path.read_text(encoding="utf-8")

    assert saved["name"] == "Warehouse"
    assert saved["password_configured"] is True
    assert "password" not in saved
    assert "do-not-store-plaintext" not in serialized
    assert "encrypted_password" in serialized


def test_nexus_database_connection_rejects_host_outside_allowlist(monkeypatch):
    monkeypatch.setenv("NEXUS_DATABASE_ALLOWED_HOSTS", "db.example.test")

    with pytest.raises(HTTPException) as error:
        nexus_api.create_database_connection(
            {
                "name": "Untrusted",
                "host": "127.0.0.1",
                "port": 5432,
                "database": "analytics",
                "username": "nexus",
                "password": "secret",
            },
            authorized_request(),
        )

    assert error.value.status_code == 422


def test_nexus_database_connection_test_uses_decrypted_password_without_exposing_it(
    tmp_path, monkeypatch
):
    from cryptography.fernet import Fernet

    profile_path = tmp_path / "connections.json"
    monkeypatch.setattr(nexus_api, "CONNECTION_PROFILES_PATH", profile_path)
    monkeypatch.setenv("NEXUS_DATABASE_ALLOWED_HOSTS", "db.example.test")
    monkeypatch.setenv(
        "NEXUS_CONNECTION_ENCRYPTION_KEY",
        Fernet.generate_key().decode("ascii"),
    )
    nexus_api.create_database_connection(
        {
            "name": "Warehouse",
            "host": "db.example.test",
            "port": 5432,
            "database": "analytics",
            "username": "nexus",
            "password": "temporary-secret",
        },
        authorized_request(),
    )
    connections = json.loads(
        nexus_api.list_database_connections(authorized_request()).body
    )["connections"]
    captured = {}

    class FakeCursor:
        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

        def execute(self, query):
            captured["query"] = query

        def fetchone(self):
            return (1,)

    class FakeConnection:
        closed = False

        def cursor(self):
            return FakeCursor()

        def close(self):
            self.closed = True

    fake_connection = FakeConnection()

    def fake_connect(**kwargs):
        captured["kwargs"] = kwargs
        return fake_connection

    import psycopg2

    monkeypatch.setattr(psycopg2, "connect", fake_connect)
    tested = nexus_api.test_database_connection(
        connections[0]["id"],
        authorized_request(),
    )
    body = json.loads(tested.body)

    assert body["status"] == "connected"
    assert captured["query"] == "SELECT 1"
    assert captured["kwargs"]["password"] == "temporary-secret"
    assert fake_connection.closed is True
    assert "temporary-secret" not in tested.body.decode("utf-8")


def test_nexus_database_connection_creation_fails_closed_without_encryption_key(
    monkeypatch,
):
    monkeypatch.setenv("NEXUS_DATABASE_ALLOWED_HOSTS", "db.example.test")
    monkeypatch.delenv("NEXUS_CONNECTION_ENCRYPTION_KEY", raising=False)

    with pytest.raises(HTTPException) as error:
        nexus_api.create_database_connection(
            {
                "name": "Warehouse",
                "host": "db.example.test",
                "port": 5432,
                "database": "analytics",
                "username": "nexus",
                "password": "temporary-secret",
            },
            authorized_request(),
        )

    assert error.value.status_code == 503


def test_nexus_final_review_requires_reason():
    with pytest.raises(HTTPException) as error:
        nexus_api.pair_decision(
            "rec_053171",
            "rec_069559",
            {"decision": "MATCH"},
            authorized_request(),
            scope="full",
        )
    assert error.value.status_code == 422


def test_nexus_review_uses_authenticated_user_as_reviewer(monkeypatch, tmp_path):
    import pandas as pd
    import api.db

    user_id = "fc0a1279-2a54-48e9-8581-6a8cc79cc91e"
    monkeypatch.setattr(nexus_api, "PREDICTIONS_PATH", tmp_path / "preds.parquet")
    monkeypatch.setattr(nexus_api, "GOLD_LABELS_PATH", tmp_path / "gold.csv")
    monkeypatch.setattr(
        api.db,
        "get_supabase_connection",
        lambda: (_ for _ in ()).throw(RuntimeError("offline test")),
    )
    monkeypatch.setattr(
        nexus_api,
        "save_gold_label_to_supabase",
        lambda record: {"record": record, "supabase_synced": False},
    )
    monkeypatch.setattr(nexus_api, "get_predictions", lambda: pd.DataFrame([{
        "record_id_l": "left-1",
        "record_id_r": "right-1",
        "match_probability": 0.91,
        "decision": "REVIEW",
    }]))
    saved_records = []

    def persist_review(record):
        saved_records.append(record)
        return {"created": True, "record": record, "pair_id": "pair-id"}

    monkeypatch.setattr(nexus_api, "persist_review_decision_to_supabase", persist_review)
    monkeypatch.setattr(
        nexus_api, "_update_prediction_decision_in_supabase", lambda *args, **kwargs: None
    )
    nexus_api.pair_decision(
        "left-1",
        "right-1",
        {
            "decision": "MATCH",
            "reviewer": "spoofed-reviewer",
            "reason": "Confirmed duplicate",
            "request_id": "request-auth-reviewer",
        },
        authorized_request(),
    )

    assert saved_records[0]["reviewer"] == user_id


def test_nexus_workspace_settings_are_validated_and_persisted(monkeypatch, tmp_path):
    settings_path = tmp_path / "workspace_settings.json"
    monkeypatch.setattr(nexus_api, "WORKSPACE_SETTINGS_PATH", settings_path)

    defaults = json.loads(nexus_api.get_workspace_settings(authorized_request()).body)
    assert defaults["settings"]["default_landing_page"] == "dashboard"
    assert not settings_path.exists()

    response = nexus_api.update_workspace_settings(
        {"workspace_name": "QA Workspace", "theme": "dark"},
        authorized_request(),
    )
    saved = json.loads(response.body)["settings"]

    assert saved["workspace_name"] == "QA Workspace"
    assert saved["theme"] == "dark"
    assert saved["timezone"] == "Asia/Jakarta"
    assert json.loads(settings_path.read_text(encoding="utf-8")) == saved


def test_nexus_workspace_settings_rejects_unregistered_default_output(monkeypatch, tmp_path):
    settings_path = tmp_path / "workspace_settings.json"
    monkeypatch.setattr(nexus_api, "WORKSPACE_SETTINGS_PATH", settings_path)
    with pytest.raises(HTTPException) as error:
        nexus_api.update_workspace_settings(
            {"default_output_destination": "nonexistent_destination"},
            authorized_request(),
        )
    assert error.value.status_code == 422
    assert "default_output_destination is not registered" in error.value.detail


@pytest.mark.parametrize("payload", [
    {"theme": "system"},
    {"preserve_source_data": "false"},
    {"database_password": "must-not-be-persisted"},
])
def test_nexus_workspace_settings_reject_invalid_or_secret_fields(payload):
    with pytest.raises(HTTPException) as error:
        nexus_api.update_workspace_settings(payload, authorized_request())
    assert error.value.status_code == 422


def test_nexus_bulk_review_uses_distinct_idempotency_keys_per_pair(monkeypatch, tmp_path):
    import pandas as pd
    import api.db

    pairs = pd.DataFrame([
        {
            "record_id_l": "left-1",
            "record_id_r": "right-1",
            "match_probability": 0.91,
            "decision": "REVIEW",
        },
        {
            "record_id_l": "left-2",
            "record_id_r": "right-2",
            "match_probability": 0.82,
            "decision": "REVIEW",
        },
    ])
    monkeypatch.setattr(nexus_api, "PREDICTIONS_PATH", tmp_path / "preds.parquet")
    monkeypatch.setattr(nexus_api, "GOLD_LABELS_PATH", tmp_path / "gold.csv")
    monkeypatch.setattr(
        api.db,
        "get_supabase_connection",
        lambda: (_ for _ in ()).throw(RuntimeError("offline test")),
    )
    monkeypatch.setattr(
        nexus_api,
        "save_gold_label_to_supabase",
        lambda record: {"record": record, "supabase_synced": False},
    )
    monkeypatch.setattr(nexus_api, "get_predictions", lambda: pairs)
    persisted = {}

    def persist_review(audit):
        existing = persisted.get(audit["request_id"])
        if existing:
            return {"created": False, "record": existing, "pair_id": "pair-id"}
        persisted[audit["request_id"]] = audit
        return {"created": True, "record": audit, "pair_id": "pair-id"}

    monkeypatch.setattr(nexus_api, "persist_review_decision_to_supabase", persist_review)
    monkeypatch.setattr(
        nexus_api, "_update_prediction_decision_in_supabase", lambda *args, **kwargs: None
    )
    payload = {
        "pair_ids": ["left-1__right-1", "left-2__right-2"],
        "decision": "MATCH",
        "reviewer": "qa-reviewer",
        "reason": "Bulk QA decision",
        "request_id": "bulk-request-1",
    }

    first = json.loads(
        nexus_api.bulk_pair_decisions(payload, authorized_request()).body
    )
    second = json.loads(
        nexus_api.bulk_pair_decisions(payload, authorized_request()).body
    )

    assert [item["status"] for item in first["results"]] == ["saved", "saved"]
    assert [item["status"] for item in second["results"]] == ["duplicate", "duplicate"]
    assert len(persisted) == 2
    assert len(set(persisted)) == 2


def test_nexus_review_database_failure_is_not_reported_as_saved(monkeypatch, tmp_path):
    import pandas as pd

    monkeypatch.setattr(nexus_api, "get_predictions", lambda: pd.DataFrame([{
        "record_id_l": "left-1",
        "record_id_r": "right-1",
        "match_probability": 0.91,
        "decision": "REVIEW",
    }]))
    def fail_persist(audit):
        raise HTTPException(status_code=503, detail="Review persistence is unavailable")

    monkeypatch.setattr(nexus_api, "persist_review_decision_to_supabase", fail_persist)
    with pytest.raises(HTTPException) as error:
        nexus_api.pair_decision(
            "left-1",
            "right-1",
            {
                "decision": "MATCH",
                "reviewer": "qa-reviewer",
                "reason": "Confirmed duplicate",
                "request_id": "request-1",
            },
            authorized_request(),
        )

    assert error.value.status_code == 503
    assert not (tmp_path / "reviews.csv").exists()


def test_nexus_run_requires_dataset_id():
    with pytest.raises(HTTPException) as error:
        nexus_api.run_dedup(
            selected_columns=[],
            scope="sample",
            request=authorized_request(),
            dataset_id=None,
        )
    assert error.value.status_code == 422


def test_nexus_review_summary_contract(monkeypatch):
    summary_row = {
        "reviewed_today": 0,
        "agreement_rate": None,
        "total_decisions": 0,
        "matches": 0,
        "substantive_decisions": 0,
        "last_reviewed_at": None,
    }
    monkeypatch.setattr(nexus_api, "query_review_audit", lambda sql, parameters=(): [summary_row])
    summary = nexus_api.review_summary(authorized_request())
    body = json.loads(summary.body)
    assert "reviewed_today" in body
    assert "agreement_rate" in body
    assert "total_decisions" in body
    assert "last_reviewed_at" in body


def test_nexus_review_history_contract(monkeypatch):
    def query(sql, parameters=()):
        if "COUNT(*)" in sql:
            return [{"total": 0}]
        return []

    monkeypatch.setattr(nexus_api, "query_review_audit", query)
    history = nexus_api.review_history(
        authorized_request(),
        page=1,
        per_page=50,
    )
    body = json.loads(history.body)
    assert "items" in body
    assert "total" in body
    assert body["page"] == 1
    assert body["per_page"] == 50


def test_enrich_job_reports_completed_scoring_stages_without_claiming_clustering():
    job = nexus_api.enrich_job_for_api({"id": "RUN-1", "status": "Completed"})

    assert [stage["status"] for stage in job["pipeline_stages"]] == [
        "completed", "completed", "completed", "completed", "completed", "completed", "not_run"
    ]


def test_nexus_jobs_list_contract():
    jobs = nexus_api.list_jobs(authorized_request(), page=1, per_page=50)
    body = json.loads(jobs.body)
    assert "jobs" in body
    assert "total" in body


def test_entity_rows_from_predictions_groups_transitive_matches_and_ignores_non_matches():
    predictions = pd.DataFrame([
        {"record_id_l": "a", "record_id_r": "b", "decision": "MATCH"},
        {"record_id_l": "b", "record_id_r": "c", "decision": "MATCH"},
        {"record_id_l": "x", "record_id_r": "y", "decision": "NON_MATCH"},
    ])

    entities, memberships = nexus_api.entity_rows_from_predictions(predictions, "run-1")

    assert len(entities) == 1
    assert entities[0][1:] == ("a", "ACTIVE", "run-1")
    assert {row[1] for row in memberships} == {"a", "b", "c"}


def test_nexus_create_job_requires_dataset_id():
    with pytest.raises(HTTPException) as error:
        nexus_api.create_job(
            authorized_request(),
            {"dataset_id": "", "table": ""},
        )
    assert error.value.status_code == 422


def test_nexus_create_job_does_not_run_repository_data_for_uploaded_dataset(monkeypatch, tmp_path):
    registry_path = tmp_path / "dataset_registry.json"
    registry_path.write_text(
        json.dumps({"datasets": [{"id": "DS-TEST", "name": "customer upload"}]}),
        encoding="utf-8",
    )
    monkeypatch.setattr(nexus_api, "DATASET_REGISTRY_PATH", registry_path)
    job_registry_path = tmp_path / "job_registry.json"
    monkeypatch.setattr(nexus_api, "JOB_REGISTRY_PATH", job_registry_path)

    with pytest.raises(HTTPException) as error:
        nexus_api.create_job(
            authorized_request(),
            {"dataset_id": "DS-TEST", "table": "crm_customers"},
        )

    assert error.value.status_code == 404
    assert "Dataset file not found on disk" in error.value.detail
    assert not job_registry_path.exists()


def test_nexus_create_job_does_not_expose_internal_errors(monkeypatch, tmp_path, caplog):
    upload_dir = tmp_path / "uploads"
    upload_dir.mkdir()
    (upload_dir / "customers.csv").write_text("record_id,first_name,last_name\n", encoding="utf-8")
    dataset_registry_path = tmp_path / "dataset_registry.json"
    dataset_registry_path.write_text(
        json.dumps({"datasets": [{
            "id": "DS-TEST",
            "name": "customer upload",
            "filename": "customers.csv",
        }]}),
        encoding="utf-8",
    )
    job_registry_path = tmp_path / "job_registry.json"
    monkeypatch.setattr(nexus_api, "DATASET_UPLOAD_DIR", upload_dir)
    monkeypatch.setattr(nexus_api, "DATASET_REGISTRY_PATH", dataset_registry_path)
    monkeypatch.setattr(nexus_api, "JOB_REGISTRY_PATH", job_registry_path)
    internal_error = "postgresql://private-user:private-password@private-host"

    def fail_read_csv(*args, **kwargs):
        raise RuntimeError(internal_error)

    monkeypatch.setattr(nexus_api.pd, "read_csv", fail_read_csv)

    with pytest.raises(HTTPException) as error:
        nexus_api.create_job(
            authorized_request(),
            {"dataset_id": "DS-TEST"},
        )

    saved_job = json.loads(job_registry_path.read_text(encoding="utf-8"))["jobs"][0]
    assert error.value.status_code == 500
    assert internal_error not in error.value.detail
    assert internal_error not in saved_job["error"]
    assert internal_error not in caplog.text
    assert saved_job["status"] == "Failed"


def test_nexus_database_ingest_registers_only_valid_read_only_dataset(monkeypatch, tmp_path):
    import api.db

    class FakeCursor:
        description = [("record_id",), ("first_name",), ("last_name",)]

        def __init__(self):
            self.commands = []

        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

        def execute(self, query, params=None):
            self.commands.append((query, params))

        def fetchall(self):
            return [("r1", "Ari", "Wijaya"), ("r2", "Dewi", "Putri")]

        def close(self):
            pass

    cursor = FakeCursor()

    class FakeConnection:
        def cursor(self):
            return cursor

    @contextmanager
    def fake_connection():
        yield FakeConnection()

    upload_dir = tmp_path / "uploads"
    registry_path = tmp_path / "dataset_registry.json"
    monkeypatch.setattr(api.db, "get_supabase_connection", fake_connection)
    monkeypatch.setattr(nexus_api, "DATASET_UPLOAD_DIR", upload_dir)
    monkeypatch.setattr(nexus_api, "DATASET_REGISTRY_PATH", registry_path)

    response = nexus_api.database_ingest(
        {"table": "customers", "limit": 2},
        authorized_request(),
    )
    body = json.loads(response.body)
    saved = json.loads(registry_path.read_text(encoding="utf-8"))

    assert body["status"] == "ingested"
    assert body["dataset"]["status"] == "Validated"
    assert body["dataset"]["rows"] == 2
    assert saved["datasets"][0]["id"] == body["dataset"]["id"]
    assert len(list(upload_dir.glob("*.csv"))) == 1
    assert cursor.commands[0][0] == "SET TRANSACTION READ ONLY"
    assert "LIMIT %s" in str(cursor.commands[1][0])
    assert cursor.commands[1][1] == (2,)


def test_nexus_database_ingest_rejects_missing_or_duplicate_record_ids(monkeypatch, tmp_path):
    import api.db

    class FakeCursor:
        def __init__(self, columns, rows):
            self.description = [(column,) for column in columns]
            self.rows = rows

        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

        def execute(self, query, params=None):
            pass

        def fetchall(self):
            return self.rows

        def close(self):
            pass

    class FakeConnection:
        def __init__(self, cursor):
            self._cursor = cursor

        def cursor(self):
            return self._cursor

    upload_dir = tmp_path / "uploads"
    monkeypatch.setattr(nexus_api, "DATASET_UPLOAD_DIR", upload_dir)
    monkeypatch.setattr(
        nexus_api,
        "DATASET_REGISTRY_PATH",
        tmp_path / "dataset_registry.json",
    )

    @contextmanager
    def connection_with(columns, rows):
        yield FakeConnection(FakeCursor(columns, rows))

    monkeypatch.setattr(
        api.db,
        "get_supabase_connection",
        lambda: connection_with(
            ["record_id", "first_name", "last_name"],
            [("r1", "Ari", "Wijaya"), ("r1", "Dewi", "Putri")],
        ),
    )
    with pytest.raises(HTTPException) as duplicate_error:
        nexus_api.database_ingest(
            {"table": "customers"},
            authorized_request(),
        )
    assert duplicate_error.value.status_code == 422
    assert "duplicate record_id" in duplicate_error.value.detail
    assert not upload_dir.exists()

    monkeypatch.setattr(
        api.db,
        "get_supabase_connection",
        lambda: connection_with(
            ["first_name", "last_name"],
            [("Ari", "Wijaya")],
        ),
    )
    with pytest.raises(HTTPException) as schema_error:
        nexus_api.database_ingest(
            {"table": "customers"},
            authorized_request(),
        )
    assert schema_error.value.status_code == 422
    assert "missing required columns: record_id" in schema_error.value.detail


@pytest.mark.parametrize("limit", [0, 50001, "10", True])
def test_nexus_database_ingest_validates_limit_without_database_access(
    monkeypatch,
    limit,
):
    import api.db

    def unexpected_connection():
        pytest.fail("database must not be accessed for invalid limits")

    monkeypatch.setattr(api.db, "get_supabase_connection", unexpected_connection)
    with pytest.raises(HTTPException) as error:
        nexus_api.database_ingest(
            {"table": "customers", "limit": limit},
            authorized_request(),
        )
    assert error.value.status_code == 422


def test_nexus_database_ingest_returns_empty_without_registering_dataset(monkeypatch, tmp_path):
    import api.db

    class FakeCursor:
        description = [("record_id",), ("first_name",), ("last_name",)]

        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

        def execute(self, query, params=None):
            pass

        def fetchall(self):
            return []

        def close(self):
            pass

    class FakeConnection:
        def cursor(self):
            return FakeCursor()

    from contextlib import contextmanager

    @contextmanager
    def fake_connection():
        yield FakeConnection()

    upload_dir = tmp_path / "uploads"
    registry_path = tmp_path / "dataset_registry.json"
    monkeypatch.setattr(api.db, "get_supabase_connection", fake_connection)
    monkeypatch.setattr(nexus_api, "DATASET_UPLOAD_DIR", upload_dir)
    monkeypatch.setattr(nexus_api, "DATASET_REGISTRY_PATH", registry_path)

    response = nexus_api.database_ingest(
        {"table": "customers"},
        authorized_request(),
    )

    assert json.loads(response.body) == {
        "status": "empty",
        "table": "customers",
        "rows": 0,
    }
    assert not upload_dir.exists()
    assert not registry_path.exists()


def test_nexus_database_tables_identifies_ingestible_allowlisted_tables(monkeypatch):
    from fastapi.responses import JSONResponse

    monkeypatch.setattr(
        nexus_api,
        "supabase_tables",
        lambda request: JSONResponse({"tables": ["customers", "external_table"], "total": 2}),
    )

    response = nexus_api.database_tables(authorized_request())
    body = json.loads(response.body)

    # Only allowlisted tables that also exist in DB are returned
    assert body["tables"] == ["customers"]
    assert body["total"] == 1


def test_nexus_database_column_preview_returns_metadata_only(monkeypatch):
    import api.db

    class FakeCursor:
        def __init__(self):
            self.commands = []

        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

        def execute(self, query, params=None):
            self.commands.append((query, params))

        def fetchall(self):
            return [
                ("record_id", "text", "NO"),
                ("email", "text", "YES"),
            ]

        def close(self):
            pass

    cursor = FakeCursor()

    class FakeConnection:
        def cursor(self):
            return cursor

    @contextmanager
    def fake_connection():
        yield FakeConnection()

    monkeypatch.setattr(api.db, "get_supabase_connection", fake_connection)

    response = nexus_api.database_table_columns("customers", authorized_request())
    body = json.loads(response.body)

    assert body["table"] == "customers"
    assert body["total"] == 2
    assert body["columns"] == [
        {"name": "record_id", "type": "text", "nullable": False},
        {"name": "email", "type": "text", "nullable": True},
    ]
    assert cursor.commands[0][0] == "SET TRANSACTION READ ONLY"
    assert cursor.commands[1][1] == ("customers",)


def test_nexus_csv_upload_accepts_dataset_without_active_model_columns(monkeypatch, tmp_path):
    upload_dir = tmp_path / "uploads"
    registry_path = tmp_path / "dataset_registry.json"
    monkeypatch.setattr(nexus_api, "DATASET_UPLOAD_DIR", upload_dir)
    monkeypatch.setattr(nexus_api, "DATASET_REGISTRY_PATH", registry_path)
    upload = nexus_api.UploadFile(
        io.BytesIO(b"record_id,first_name,last_name\nr1,Ari,Wijaya\n"),
        filename="customers.csv",
    )

    response = asyncio.run(nexus_api.upload_dataset(authorized_request(), upload))

    assert response.status_code == 200
    assert registry_path.exists()
    assert list(upload_dir.glob("*.csv"))


def test_nexus_csv_upload_detects_semicolon_delimiter(monkeypatch, tmp_path):
    upload_dir = tmp_path / "uploads"
    registry_path = tmp_path / "dataset_registry.json"
    monkeypatch.setattr(nexus_api, "DATASET_UPLOAD_DIR", upload_dir)
    monkeypatch.setattr(nexus_api, "DATASET_REGISTRY_PATH", registry_path)
    upload = nexus_api.UploadFile(
        io.BytesIO(
            b"record_id;nama_depan;nama_belakang\n"
            b"r1;Ari;Wijaya\n"
        ),
        filename="semicolon.csv",
    )

    response = asyncio.run(nexus_api.upload_dataset(authorized_request(), upload))

    assert response.status_code == 200
    stored = pd.read_csv(next(upload_dir.glob("*.csv")))
    assert list(stored["record_id"]) == ["r1"]
    assert "first_name" in stored.columns
    assert "last_name" in stored.columns


def test_nexus_evaluation_uses_holdout_gold_labels(monkeypatch):
    monkeypatch.setattr(nexus_api, "_evaluation_entity_monitoring", lambda: {})
    monkeypatch.setattr(nexus_api, "get_predictions", lambda: pd.DataFrame([
        {"record_id_l": "a", "record_id_r": "b", "match_probability": 0.95, "decision": "MATCH"},
        {"record_id_l": "c", "record_id_r": "d", "match_probability": 0.90, "decision": "MATCH"},
    ]))
    monkeypatch.setattr(nexus_api, "_load_holdout_gold_labels", lambda: pd.DataFrame([
        {"record_id_l": "a", "record_id_r": "b", "label": "MATCH"},
        {"record_id_l": "c", "record_id_r": "d", "label": "NO_MATCH"},
    ]))

    response = nexus_api.evaluation_metrics(authorized_request())
    body = json.loads(response.body)

    assert body["status"] == "evaluated"
    assert body["evaluation_samples"] == 2
    assert body["confusion_matrix"] == {"tp": 1, "fp": 1, "fn": 0, "tn": 0}
    assert body["holdout_split"] == "public.gold_labels.split=eval"


def test_nexus_conflicts_filter_status_and_type(monkeypatch):
    import api.db

    class FakeCursor:
        def __init__(self):
            self.query = ""
            self.params = None

        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

        def execute(self, query, params=None):
            if "WHERE" not in query:
                return
            self.query = query
            self.params = params

        def fetchall(self):
            return [(
                "b56c4089-2454-4538-801f-2c7f0aef8de5",
                "ent_test_003",
                "rec_000003",
                "rec_000004",
                "PHONE_FORMAT_VARIATION",
                "Nomor telepon berbeda format",
                "OPEN",
                pd.Timestamp("2026-11-23T07:02:28+00:00"),
            )]

    cursor = FakeCursor()

    class FakeConnection:
        def cursor(self):
            return cursor

    @contextmanager
    def fake_connection():
        yield FakeConnection()

    monkeypatch.setattr(api.db, "get_supabase_connection", fake_connection)

    response = nexus_api.supabase_conflicts(
        authorized_request(),
        status="OPEN",
        conflict_type="PHONE_FORMAT_VARIATION",
    )
    body = json.loads(response.body)

    assert cursor.params == ("OPEN", "PHONE_FORMAT_VARIATION")
    assert "WHERE status = %s" in cursor.query
    assert "conflict_type = %s" in cursor.query
    assert body["total"] == 1
    assert body["conflicts"][0]["status"] == "OPEN"


def test_nexus_conflict_resolve_updates_status(monkeypatch):
    import api.db

    conflict_id = "b56c4089-2454-4538-801f-2c7f0aef8de5"

    class FakeCursor:
        def __init__(self):
            self.query = ""
            self.params = None

        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

        def execute(self, query, params=None):
            self.query = query
            self.params = params

        def fetchone(self):
            return (conflict_id, "RESOLVED")

    cursor = FakeCursor()

    class FakeConnection:
        def __init__(self):
            self.committed = False

        def cursor(self):
            return cursor

        def commit(self):
            self.committed = True

    connection = FakeConnection()

    @contextmanager
    def fake_connection():
        yield connection

    monkeypatch.setattr(api.db, "get_supabase_connection", fake_connection)

    response = nexus_api.resolve_supabase_conflict(
        conflict_id,
        authorized_request(),
        {"status": "RESOLVED"},
    )
    body = json.loads(response.body)

    assert response.status_code == 200
    assert body["conflict_id"] == conflict_id
    assert body["status"] == "RESOLVED"
    assert connection.committed is True
    assert cursor.params == ("RESOLVED", conflict_id)


def test_nexus_conflict_resolve_rejects_unknown_status():
    with pytest.raises(HTTPException) as error:
        nexus_api.resolve_supabase_conflict(
            "b56c4089-2454-4538-801f-2c7f0aef8de5",
            authorized_request(),
            {"status": "COMPLETED"},
        )

    assert error.value.status_code == 422
    assert "Unsupported conflict status" in error.value.detail


def test_nexus_csv_upload_generates_record_id_and_maps_aliases(monkeypatch, tmp_path):
    upload_dir = tmp_path / "uploads"
    registry_path = tmp_path / "dataset_registry.json"
    monkeypatch.setattr(nexus_api, "DATASET_UPLOAD_DIR", upload_dir)
    monkeypatch.setattr(nexus_api, "DATASET_REGISTRY_PATH", registry_path)
    upload = nexus_api.UploadFile(
        io.BytesIO(
            b"nama_depan,nama_belakang,e_mail\n"
            b"Ari,Wijaya,ari@example.com\n"
            b"Dewi,Putri,dewi@example.com\n"
        ),
        filename="aliases.csv",
    )

    response = asyncio.run(nexus_api.upload_dataset(authorized_request(), upload))

    assert response.status_code == 200
    stored = pd.read_csv(next(upload_dir.glob("*.csv")))
    assert list(stored["record_id"]) == ["rec_000001", "rec_000002"]
    assert "first_name" in stored.columns
    assert "last_name" in stored.columns
    assert "email" in stored.columns


def test_nexus_csv_upload_rejects_duplicate_record_ids(monkeypatch, tmp_path):
    upload_dir = tmp_path / "uploads"
    registry_path = tmp_path / "dataset_registry.json"
    monkeypatch.setattr(nexus_api, "DATASET_UPLOAD_DIR", upload_dir)
    monkeypatch.setattr(nexus_api, "DATASET_REGISTRY_PATH", registry_path)

    upload = nexus_api.UploadFile(
        io.BytesIO(
            b"record_id,first_name,last_name\n"
            b"r1,Ari,Wijaya\n"
            b"r1,Dewi,Putri\n"
        ),
        filename="customers.csv",
    )
    with pytest.raises(HTTPException) as error:
        asyncio.run(nexus_api.upload_dataset(authorized_request(), upload))

    assert error.value.status_code == 422
    assert "duplicate record_id" in error.value.detail
    assert not list(upload_dir.glob("*.csv"))
    assert not registry_path.exists()


def test_nexus_dataset_inspect_suggests_mapping(monkeypatch, tmp_path):
    monkeypatch.setattr(nexus_api, "DATASET_UPLOAD_DIR", tmp_path / "uploads")
    upload = nexus_api.UploadFile(
        io.BytesIO(b"Client Name,Client Email\nAri,ari@example.com\n"),
        filename="clients.csv",
    )

    body = json.loads(asyncio.run(nexus_api.inspect_upload(authorized_request(), upload)).body)

    assert body["rows"] == 1
    assert body["columns"] == ["Client Name", "Client Email"]
    assert body["targets"] == sorted(body["targets"])
    assert "record_id" in body["targets"]


def test_nexus_csv_upload_applies_explicit_column_mapping(monkeypatch, tmp_path):
    upload_dir = tmp_path / "uploads"
    registry_path = tmp_path / "dataset_registry.json"
    monkeypatch.setattr(nexus_api, "DATASET_UPLOAD_DIR", upload_dir)
    monkeypatch.setattr(nexus_api, "DATASET_REGISTRY_PATH", registry_path)
    upload = nexus_api.UploadFile(
        io.BytesIO(b"Client Name,Last Name,Client Email\nAri,Ari Last,ari@example.com\n"),
        filename="clients.csv",
    )

    response = asyncio.run(nexus_api.upload_dataset(
        authorized_request(), upload,
        json.dumps({"Client Name": "first_name", "Last Name": "last_name", "Client Email": "email"}),
    ))

    assert response.status_code == 200
    stored = pd.read_csv(next(upload_dir.glob("*.csv")))
    assert "first_name" in stored.columns
    assert "last_name" in stored.columns
    assert "email" in stored.columns
    assert stored["record_id"].tolist()[0].startswith("rec_")


def test_nexus_csv_upload_rejects_unknown_mapping_target(monkeypatch, tmp_path):
    upload_dir = tmp_path / "uploads"
    monkeypatch.setattr(nexus_api, "DATASET_UPLOAD_DIR", upload_dir)
    monkeypatch.setattr(nexus_api, "DATASET_REGISTRY_PATH", tmp_path / "dataset_registry.json")
    upload = nexus_api.UploadFile(
        io.BytesIO(b"Client Name\nAri\n"),
        filename="clients.csv",
    )

    with pytest.raises(HTTPException) as error:
        asyncio.run(nexus_api.upload_dataset(
            authorized_request(), upload, json.dumps({"Client Name": "password"}),
        ))

    assert error.value.status_code == 422
    assert "Unsupported target column" in error.value.detail
    assert not list(upload_dir.glob("*.csv"))


def test_nexus_stats_empty_predictions_are_json_serializable(monkeypatch):
    monkeypatch.setattr(nexus_api, "_load_last_run_predictions", lambda: None)
    monkeypatch.setattr(nexus_api, "_latest_completed_job", lambda: None)
    monkeypatch.setattr(nexus_api, "_LAST_JOB_PAIRS", 0)
    monkeypatch.setattr(nexus_api, "_LAST_JOB_RECORDS", 0)
    monkeypatch.setattr(
        nexus_api, "get_predictions",
        lambda: pd.DataFrame({"decision": [], "match_probability": []}),
    )
    payload = json.loads(nexus_api.stats().body)
    assert payload["total_pairs"] == 0
    assert payload["avg_probability"] == 0.0


def test_nexus_retrain_uses_supported_run_all_flags(monkeypatch, tmp_path):
    captured = {}

    class FakeProcess:
        pid = 4242

    def fake_popen(args, **kwargs):
        captured["args"] = args
        return FakeProcess()

    monkeypatch.setattr(nexus_api.subprocess, "Popen", fake_popen)
    monkeypatch.setattr(nexus_api, "pipeline_locked", lambda: False)
    monkeypatch.setattr(nexus_api, "OUTPUT_DIR", tmp_path)
    monkeypatch.setattr(nexus_api, "_start_tailer", lambda *args, **kwargs: None)

    response = nexus_api.model_retrain(
        authorized_request(), {"skip_blocking_benchmark": True}
    )
    assert response.status_code == 200
    assert "--full" not in captured["args"]
    assert "--skip-blocking-benchmark" in captured["args"]


def test_nexus_retrain_log_returns_bytes_since_offset(monkeypatch, tmp_path):
    log_path = tmp_path / "retrain.log"
    log_path.write_bytes(b"baris satu\nbaris dua\n")
    monkeypatch.setattr(nexus_api, "OUTPUT_DIR", tmp_path)
    monkeypatch.setattr(nexus_api, "pipeline_locked", lambda: True)

    first = json.loads(nexus_api.retrain_log(authorized_request(), offset=0).body)
    second = json.loads(nexus_api.retrain_log(authorized_request(), offset=11).body)

    assert first["text"] == "baris satu\nbaris dua\n"
    assert second["text"] == "baris dua\n"
    assert first["size"] == len(b"baris satu\nbaris dua\n")
    assert first["running"] is True


def test_nexus_rollback_invalidates_prediction_cache(monkeypatch, tmp_path):
    model_path = tmp_path / "latest.json"
    model_path.parent.mkdir(parents=True, exist_ok=True)
    model_path.write_text("{}", encoding="utf-8")
    monkeypatch.setattr(nexus_api, "MODEL_PATH", model_path)
    monkeypatch.setattr(nexus_api, "_predictions_df", pd.DataFrame({"a": [1]}))

    version = next(p.name for p in (nexus_api.PROJECT_ROOT / "models").iterdir()
                   if (p / "metadata.json").exists())
    response = nexus_api.model_rollback({"version": version}, authorized_request())

    assert response.status_code == 200
    assert nexus_api._predictions_df is None


def test_save_gold_label_falls_back_only_when_table_missing(monkeypatch):
    import api.db as db

    class DbError(Exception):
        def __init__(self, pgcode):
            super().__init__(pgcode)
            self.pgcode = pgcode

    def boom(code):
        def _raise(*args, **kwargs):
            raise DbError(code)
        return _raise

    fallback_calls = []
    monkeypatch.setattr(
        nexus_api,
        "save_gold_label_to_supabase",
        lambda record: fallback_calls.append(record) or {"fallback": True},
    )
    record = {
        "decision": "MATCH",
        "record_id_l": "a",
        "record_id_r": "b",
        "reviewer": "tester",
    }

    monkeypatch.setattr(db, "get_supabase_connection", boom("42P01"))
    assert nexus_api._save_gold_label(record) == {"fallback": True}
    assert fallback_calls

    monkeypatch.setattr(db, "get_supabase_connection", boom("42501"))
    with pytest.raises(DbError):
        nexus_api._save_gold_label(record)
