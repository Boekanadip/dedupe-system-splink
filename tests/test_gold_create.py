"""Test that creating a pair decision saves a gold label."""

import os
import json
import psycopg2
from urllib.parse import quote
import pandas as pd

# Setup env
os.environ["DEDUP_API_KEY"] = "nexus-test-key"

# Read the SUPABASE_DATABASE_URL from .env
env_path = os.path.join(os.path.dirname(__file__), ".env")
import dotenv
dotenv.load_dotenv(dotenv_path=env_path)

db_url = os.environ.get("SUPABASE_DATABASE_URL", "")
password = os.environ.get("SUPABASE_PASSWORD", "")

if db_url:
    if "[" in db_url and "]" in db_url:
        start = db_url.find("[")
        end = db_url.find("]", start)
        quoted_pw = quote(password, safe="") if password else ""
        db_url = f"{db_url[:start]}{quoted_pw}{db_url[end+1:]}"
    if not db_url.startswith("postgres"):
        db_url = f"postgresql://postgres:{quote(password, safe='') or ''}@{db_url}"

print(f"Connecting to Supabase...")

conn = psycopg2.connect(db_url, sslmode="require")
cur = conn.cursor()

# Check initial state
cur.execute("SELECT COUNT(*) FROM public.gold_labels")
initial_count = cur.fetchone()[0]
print(f"Initial gold_labels rows: {initial_count}")

# Now test via the API
import api.app as nexus_api
from fastapi.testclient import TestClient

client = TestClient(nexus_api.app)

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
    return scope

# First, set up predictions
df = pd.DataFrame([
    {"record_id_l": "rec_001", "record_id_r": "rec_002", 
     "match_probability": 0.95, "match_weight": 8.5, "decision": "MATCH"},
])
nexus_api._predictions_df = df
nexus_api._predictions_mtime = 0
nexus_api._predictions_source = "test"

print("Testing pair decision...")
try:
    response = nexus_api.pair_decision(
        "rec_001",
        "rec_002",
        {"decision": "MATCH", "reviewer": "test_user", "reason": "Test decision"},
        authorized_request(),
        scope="full",
    )
    body = json.loads(response.body)
    print(f"API Response status: {response.status_code}")
    print(f"API Response body: {json.dumps(body, indent=2, ensure_ascii=False)}")
    
    # Check gold_labels after
    cur.execute("SELECT COUNT(*) FROM public.gold_labels")
    after_count = cur.fetchone()[0]
    print(f"\nGold_labels rows after: {after_count}")
    print(f"Rows added: {after_count - initial_count}")
    
    if after_count > initial_count:
        # Show the new row
        cur.execute("SELECT label_id, pair_key, label, split, split_method, is_active FROM public.gold_labels ORDER BY label_id DESC LIMIT 1")
        row = cur.fetchone()
        print(f"\nNew gold label: label_id={row[0]}, pair_key={row[1]}, label={row[2]}, split={row[3]}, split_method={row[4]}, is_active={row[5]}")
    
except Exception as e:
    print(f"Error during API test: {type(e).__name__}: {e}")
    import traceback
    traceback.print_exc()

# Also test REVIEW decision (should NOT create gold label)
print("\n\n--- Testing REVIEW decision (should NOT create gold label) ---")

# Set up another prediction
df2 = pd.DataFrame([
    {"record_id_l": "rec_003", "record_id_r": "rec_004", 
     "match_probability": 0.70, "match_weight": 5.2, "decision": "REVIEW"},
])
nexus_api._predictions_df = df2
nexus_api._predictions_mtime = 0
nexus_api._predictions_source = "test"

count_before = cur.fetchone()[0] if False else cur.execute("SELECT COUNT(*) FROM public.gold_labels").fetchone()[0]

try:
    response2 = nexus_api.pair_decision(
        "rec_003",
        "rec_004",
        {"decision": "REVIEW", "reviewer": "test_user", "reason": "Unsure, need more data"},
        authorized_request(),
        scope="full",
    )
    body2 = json.loads(response2.body)
    print(f"API Response status: {response2.status_code}")
    print(f"API Response body: {json.dumps(body2, indent=2, ensure_ascii=False)}")
    
    # Check gold_labels after REVIEW
    cur.execute("SELECT COUNT(*) FROM public.gold_labels")
    after_review_count = cur.fetchone()[0]
    print(f"\nGold_labels rows after REVIEW: {after_review_count}")
    print(f"Rows added (should be 0): {after_review_count - initial_count}")
    
finally:
    cur.close()
    conn.close()

print("\nDone!")
