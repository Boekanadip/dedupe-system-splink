"Database operations for API"
import os
import threading
import psycopg2
from psycopg2 import pool as psycopg2_pool
from psycopg2.extras import RealDictCursor
from contextlib import contextmanager
from dotenv import load_dotenv
from pathlib import Path
from urllib.parse import quote, urlsplit

# Load .env file (force reload)
env_path = Path(__file__).parent.parent / ".env"
load_dotenv(dotenv_path=env_path, override=True)

POSTGRES_HOST = os.environ.get("POSTGRES_HOST", "localhost")
POSTGRES_PORT = os.environ.get("POSTGRES_PORT", "5432")
POSTGRES_DB = os.environ.get("POSTGRES_DB", "crm")
POSTGRES_USER = os.environ.get("POSTGRES_USER", "crm_user")
POSTGRES_PASSWORD = os.environ.get("POSTGRES_PASSWORD")


_POOL_LOCK = threading.Lock()
_LOCAL_POOL = None
_SUPABASE_POOL = None
_SUPABASE_POOL_URL = None


def _get_pool_bounds():
    minconn = max(1, int(os.environ.get("DB_POOL_MIN", "1")))
    maxconn = max(minconn, int(os.environ.get("DB_POOL_MAX", "10")))
    return minconn, maxconn


def _borrow_connection(pool_instance):
    conn = pool_instance.getconn()
    if conn.closed:
        pool_instance.putconn(conn, close=True)
        conn = pool_instance.getconn()
    return conn


def _return_connection(pool_instance, conn):
    if conn is None:
        return
    if conn.closed:
        pool_instance.putconn(conn, close=True)
        return
    try:
        if not conn.autocommit:
            conn.rollback()
        pool_instance.putconn(conn)
    except Exception:
        pool_instance.putconn(conn, close=True)


def _get_local_pool():
    global _LOCAL_POOL
    if _LOCAL_POOL is None:
        with _POOL_LOCK:
            if _LOCAL_POOL is None:
                if not POSTGRES_PASSWORD:
                    raise RuntimeError("POSTGRES_PASSWORD belum diset untuk koneksi PostgreSQL lokal")
                url = f"postgresql://{POSTGRES_USER}:{POSTGRES_PASSWORD}@{POSTGRES_HOST}:{POSTGRES_PORT}/{POSTGRES_DB}"
                minconn, maxconn = _get_pool_bounds()
                _LOCAL_POOL = psycopg2_pool.ThreadedConnectionPool(minconn, maxconn, dsn=url)
    return _LOCAL_POOL


def _build_supabase_url():
    url = os.getenv("SUPABASE_DATABASE_URL")
    password = os.getenv("SUPABASE_PASSWORD") or os.getenv("PASSWORD_SUPABASE")

    if not url:
        raise RuntimeError("SUPABASE_DATABASE_URL belum diset")

    if "[" in url and "]" in url:
        if not password:
            raise RuntimeError("Password Supabase belum diset (SUPABASE_PASSWORD)")
        start = url.find("[")
        end = url.find("]", start)
        url = f"{url[:start]}{quote(password, safe='')}{url[end + 1:]}"

    if not url.startswith("postgres"):
        if not password:
            raise RuntimeError("Password Supabase belum diset (SUPABASE_PASSWORD)")
        url = f"postgresql://postgres:{quote(password, safe='')}@{url}"

    return url


def _get_supabase_pool():
    global _SUPABASE_POOL, _SUPABASE_POOL_URL
    url = _build_supabase_url()
    if _SUPABASE_POOL is None or _SUPABASE_POOL_URL != url:
        with _POOL_LOCK:
            if _SUPABASE_POOL is None or _SUPABASE_POOL_URL != url:
                if _SUPABASE_POOL is not None:
                    _SUPABASE_POOL.closeall()
                minconn, maxconn = _get_pool_bounds()
                _SUPABASE_POOL = psycopg2_pool.ThreadedConnectionPool(
                    minconn,
                    maxconn,
                    dsn=url,
                    sslmode="require",
                    connect_timeout=10,
                )
                _SUPABASE_POOL_URL = url
    return _SUPABASE_POOL


@contextmanager
def get_connection():
    pool_instance = _get_local_pool()
    conn = _borrow_connection(pool_instance)
    try:
        yield conn
    finally:
        _return_connection(pool_instance, conn)


@contextmanager
def get_supabase_connection():
    pool_instance = _get_supabase_pool()
    conn = _borrow_connection(pool_instance)
    try:
        yield conn
    finally:
        _return_connection(pool_instance, conn)

@contextmanager
def get_cursor():
    with get_connection() as conn:
        cursor = conn.cursor(cursor_factory=RealDictCursor)
        try:
            yield cursor
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            cursor.close()


def get_match_stats():
    with get_connection() as conn:
        with conn.cursor() as cursor:
            cursor.execute("""
                SELECT match_status, COUNT(*) as count
                FROM splink_data.customer_matches
                GROUP BY match_status
            """)
            return dict(cursor.fetchall())


def get_review_queue_stats():
    with get_connection() as conn:
        with conn.cursor() as cursor:
            cursor.execute("""
                SELECT status, COUNT(*) as count
                FROM splink_data.review_queue
                GROUP BY status
            """)
            return dict(cursor.fetchall())
