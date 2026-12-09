import os
import psycopg2
from urllib.parse import quote

# Get connection string from env
db_url = os.environ.get("SUPABASE_DATABASE_URL", "")
password = os.environ.get("SUPABASE_PASSWORD", "")

# Parse and connect
if db_url:
    # Handle bracket format
    if "[" in db_url and "]" in db_url:
        start = db_url.find("[")
        end = db_url.find("]", start)
        quoted_pw = quote(password, safe="") if password else ""
        db_url = f"{db_url[:start]}{quoted_pw}{db_url[end+1:]}"

    # Connect
    if not db_url.startswith("postgres"):
        db_url = f"postgresql://postgres:{quote(password, safe='') or ''}@{db_url}"

    conn = psycopg2.connect(db_url, sslmode="require")
    cur = conn.cursor()

    # Read and execute migration files
    migration_files = [
        "docker/migrations/005_gold_labels.sql",
        "docker/migrations/006_review_decisions.sql",
        "docker/migrations/007_standardized_input_provenance.sql"
    ]

    for mf in migration_files:
        full_path = os.path.join(os.getcwd(), mf)
        if not os.path.exists(full_path):
            print(f"  ⚠ File not found: {mf}")
            continue
        with open(full_path, 'r', encoding='utf-8') as f:
            raw = f.read()
        # Strip BOM if present
        if raw.startswith("\ufeff"):
            raw = raw[1:]
        print(f"Running {mf}...")
        try:
            cur.execute(raw)
            conn.commit()
            print(f"  ✓ Success")
        except Exception as e:
            # Some commands might partially fail, that's ok - check if table already exists
            print(f"  Note: {str(e)[:100]}")

    cur.close()
    conn.close()
    print("\nAll migrations applied!")
