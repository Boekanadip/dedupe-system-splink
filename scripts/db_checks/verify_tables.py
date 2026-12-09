import os
import psycopg2
from urllib.parse import quote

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

    conn = psycopg2.connect(db_url, sslmode="require")
    cur = conn.cursor()

    # Check tables
    cur.execute("""
        SELECT table_name FROM information_schema.tables
        WHERE table_schema='public'
        AND table_name IN ('gold_labels', 'review_decisions', 'processed_customers')
        ORDER BY table_name
    """)
    tables = cur.fetchall()
    print('Tables:', [t[0] for t in tables])

    # Check gold_labels columns
    gold_table = None
    for t in tables:
        if t[0] == 'gold_labels':
            gold_table = t[0]
            break

    if gold_table:
        cur.execute("""
            SELECT column_name, data_type, is_nullable
            FROM information_schema.columns
            WHERE table_schema='public' AND table_name='gold_labels'
            ORDER BY ordinal_position
        """)
        cols = cur.fetchall()
        print('\ngold_labels columns:')
        for c in cols:
            print(f'  {c[0]}: {c[1]} ({c[2]})')

    # Check review_decisions columns
    rev_table = None
    for t in tables:
        if t[0] == 'review_decisions':
            rev_table = t[0]
            break

    if rev_table:
        cur.execute("""
            SELECT column_name, data_type, is_nullable
            FROM information_schema.columns
            WHERE table_schema='public' AND table_name='review_decisions'
            ORDER BY ordinal_position
        """)
        cols = cur.fetchall()
        print('\nreview_decisions columns:')
        for c in cols:
            print(f'  {c[0]}: {c[1]} ({c[2]})')

    # Check processed_customers columns
    pc_table = None
    for t in tables:
        if t[0] == 'processed_customers':
            pc_table = t[0]
            break

    if pc_table:
        cur.execute("""
            SELECT column_name, data_type, is_nullable
            FROM information_schema.columns
            WHERE table_schema='public' AND table_name='processed_customers'
            ORDER BY ordinal_position
        """)
        cols = cur.fetchall()
        print('\nprocessed_customers columns:')
        for c in cols:
            print(f'  {c[0]}: {c[1]} ({c[2]})')

    cur.close()
    conn.close()
