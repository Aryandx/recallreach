"""
Storage layer.

Runs on SQLite with no configuration at all, and on Postgres/Supabase the moment
DATABASE_URL is set. Both paths execute the same SQL; only the parameter marker
and a couple of type names differ, which is handled in one place here.

SQLite default is deliberate. A judge, a teammate, or a pharmacist evaluating the
tool can clone the repository and have a working system in one command with no
cloud account. Supabase becomes worthwhile when several pharmacies need to share
one feed and row-level security has to separate them.
"""

from __future__ import annotations

# Read .env before any module reads os.environ. setup_google.py and the MongoDB
# setup both write credentials there, and without this they were written to a
# file nothing ever opened.
try:
    from dotenv import load_dotenv
    from pathlib import Path as _Path
    load_dotenv(_Path(__file__).resolve().parent.parent / ".env")
except ImportError:      # python-dotenv is optional; env vars still work
    pass

import json
import os
import sqlite3
from contextlib import contextmanager
from pathlib import Path

# A frozen build has no writable package directory, so the launcher points
# this at the folder beside the executable.
DATA_DIR = Path(os.getenv("RECALLREACH_DATA")
                or Path(__file__).resolve().parent.parent / "data")
SQLITE_PATH = DATA_DIR / "nsqguard.db"

DATABASE_URL = os.getenv("DATABASE_URL", "").strip()
IS_POSTGRES = DATABASE_URL.startswith(("postgres://", "postgresql://"))

SCHEMA = """
CREATE TABLE IF NOT EXISTS pharmacy (
    id              INTEGER PRIMARY KEY,
    name            TEXT NOT NULL,
    licence_no      TEXT,
    city            TEXT,
    email           TEXT,
    phone           TEXT,
    inspector_email TEXT
);

CREATE TABLE IF NOT EXISTS inventory (
    id            INTEGER PRIMARY KEY,
    pharmacy_id   INTEGER NOT NULL,
    batch_no      TEXT NOT NULL,
    product_name  TEXT NOT NULL,
    manufacturer  TEXT,
    quantity      INTEGER DEFAULT 0,
    unit          TEXT,
    unit_price    REAL DEFAULT 0,
    expiry        TEXT,
    supplier      TEXT,
    added_at      TEXT,
    status        TEXT DEFAULT 'ON_SHELF'
);

CREATE TABLE IF NOT EXISTS nsq_batch (
    uid              TEXT PRIMARY KEY,
    batch_no         TEXT,
    batch_key        TEXT,
    product_name     TEXT,
    product_key      TEXT,
    manufacturer     TEXT,
    manufacturer_key TEXT,
    failure_text     TEXT,
    failure_tags     TEXT,
    recall_class     TEXT,
    severity         TEXT,
    deadline_hours   INTEGER,
    reporting_source TEXT,
    tested_by        TEXT,
    reported_month   TEXT,
    mfg_date         TEXT,
    expiry_date      TEXT,
    tab              TEXT,
    matchable        INTEGER DEFAULT 1,
    first_seen       TEXT
);

CREATE TABLE IF NOT EXISTS alert (
    id            INTEGER PRIMARY KEY,
    pharmacy_id   INTEGER NOT NULL,
    inventory_id  INTEGER NOT NULL,
    nsq_uid       TEXT NOT NULL,
    score         REAL,
    band          TEXT,
    batch_score   REAL,
    product_score REAL,
    mfr_score     REAL,
    reasons       TEXT,
    severity      TEXT,
    recall_class  TEXT,
    deadline_at   TEXT,
    status        TEXT DEFAULT 'OPEN',
    created_at    TEXT,
    updated_at    TEXT,
    notified_at   TEXT
);

CREATE TABLE IF NOT EXISTS ledger (
    id            INTEGER PRIMARY KEY,
    pharmacy_id   INTEGER NOT NULL,
    alert_id      INTEGER,
    batch_no      TEXT,
    product_name  TEXT,
    action        TEXT NOT NULL,
    actor         TEXT,
    notes         TEXT,
    match_score   REAL,
    band          TEXT,
    created_at    TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS sync_run (
    id             INTEGER PRIMARY KEY,
    started_at     TEXT,
    finished_at    TEXT,
    fetch_seconds  REAL,
    months_fetched INTEGER,
    months_failed  INTEGER,
    raw_records    INTEGER,
    clean_records  INTEGER,
    new_records    INTEGER,
    alerts_opened  INTEGER,
    emails_sent    INTEGER,
    stats          TEXT,
    ok             INTEGER DEFAULT 1,
    error          TEXT
);

CREATE TABLE IF NOT EXISTS app_user (
    id            INTEGER PRIMARY KEY,
    email         TEXT NOT NULL UNIQUE,
    password_hash TEXT,
    name          TEXT,
    created_at    TEXT,
    last_login    TEXT,
    disabled      INTEGER DEFAULT 0,
    external_id   TEXT
);

CREATE TABLE IF NOT EXISTS session (
    token_hash TEXT PRIMARY KEY,
    user_id    TEXT NOT NULL,
    created_at TEXT,
    expires_at TEXT
);

CREATE TABLE IF NOT EXISTS pharmacy_user (
    user_id     TEXT NOT NULL,
    pharmacy_id INTEGER NOT NULL,
    role        TEXT NOT NULL DEFAULT 'pharmacist',
    created_at  TEXT,
    PRIMARY KEY (user_id, pharmacy_id)
);

CREATE TABLE IF NOT EXISTS import_run (
    id            INTEGER PRIMARY KEY,
    pharmacy_id   INTEGER NOT NULL,
    filename      TEXT,
    actor         TEXT,
    rows_total    INTEGER DEFAULT 0,
    rows_imported INTEGER DEFAULT 0,
    rows_updated  INTEGER DEFAULT 0,
    rows_skipped  INTEGER DEFAULT 0,
    alerts_opened INTEGER DEFAULT 0,
    mapping       TEXT,
    problems      TEXT,
    created_at    TEXT
);

CREATE INDEX IF NOT EXISTS idx_user_external ON app_user(external_id);
CREATE INDEX IF NOT EXISTS idx_session_user ON session(user_id);
CREATE INDEX IF NOT EXISTS idx_inv_pharmacy ON inventory(pharmacy_id);
CREATE INDEX IF NOT EXISTS idx_nsq_batchkey ON nsq_batch(batch_key);
CREATE INDEX IF NOT EXISTS idx_alert_pharmacy ON alert(pharmacy_id, status);
CREATE INDEX IF NOT EXISTS idx_ledger_pharmacy ON ledger(pharmacy_id);
"""


def _pg_schema(sql: str) -> str:
    """SQLite autoincrement spelling -> Postgres."""
    return sql.replace("INTEGER PRIMARY KEY", "SERIAL PRIMARY KEY")


class Database:
    """Thin wrapper so callers write one dialect of SQL."""

    def __init__(self, url: str | None = None):
        self.url = url if url is not None else DATABASE_URL
        self.is_pg = self.url.startswith(("postgres://", "postgresql://"))
        if not self.is_pg:
            DATA_DIR.mkdir(parents=True, exist_ok=True)

    @property
    def placeholder(self) -> str:
        return "%s" if self.is_pg else "?"

    @contextmanager
    def connect(self):
        if self.is_pg:
            import psycopg2
            import psycopg2.extras
            conn = psycopg2.connect(self.url)
            conn.autocommit = False
            try:
                yield conn
                conn.commit()
            except Exception:
                conn.rollback()
                raise
            finally:
                conn.close()
        else:
            conn = sqlite3.connect(SQLITE_PATH, timeout=30)
            conn.row_factory = sqlite3.Row
            # WAL lets the API read while a sync writes, instead of blocking.
            conn.execute("PRAGMA journal_mode=WAL")
            conn.execute("PRAGMA foreign_keys=ON")
            try:
                yield conn
                conn.commit()
            except Exception:
                conn.rollback()
                raise
            finally:
                conn.close()

    def q(self, sql: str) -> str:
        """Translate '?' placeholders to the active dialect."""
        return sql.replace("?", "%s") if self.is_pg else sql

    def init_schema(self) -> None:
        sql = _pg_schema(SCHEMA) if self.is_pg else SCHEMA
        with self.connect() as conn:
            cur = conn.cursor()
            for statement in filter(None, (s.strip() for s in sql.split(";"))):
                cur.execute(statement)

    # --- helpers -----------------------------------------------------------

    def rows(self, sql: str, params: tuple = ()) -> list[dict]:
        with self.connect() as conn:
            cur = conn.cursor()
            cur.execute(self.q(sql), params)
            cols = [d[0] for d in cur.description]
            return [dict(zip(cols, r)) for r in cur.fetchall()]

    def row(self, sql: str, params: tuple = ()) -> dict | None:
        got = self.rows(sql, params)
        return got[0] if got else None

    def execute(self, sql: str, params: tuple = ()) -> None:
        with self.connect() as conn:
            conn.cursor().execute(self.q(sql), params)

    def executemany(self, sql: str, seq: list[tuple]) -> None:
        if not seq:
            return
        with self.connect() as conn:
            conn.cursor().executemany(self.q(sql), seq)

    def insert_returning_id(self, sql: str, params: tuple) -> int:
        with self.connect() as conn:
            cur = conn.cursor()
            if self.is_pg:
                cur.execute(self.q(sql) + " RETURNING id", params)
                return cur.fetchone()[0]
            cur.execute(self.q(sql), params)
            return cur.lastrowid

    def scalar(self, sql: str, params: tuple = ()) -> int:
        with self.connect() as conn:
            cur = conn.cursor()
            cur.execute(self.q(sql), params)
            got = cur.fetchone()
            return got[0] if got else 0


db = Database()


def upsert_nsq(records: list, now_iso: str) -> int:
    """
    Store the feed. Returns the count of records not previously seen - that
    number is what "new since yesterday" means on the dashboard, and it is what
    drives which alerts get an email.
    """
    if not records:
        return 0
    existing = {r["uid"] for r in db.rows("SELECT uid FROM nsq_batch")}
    fresh = [r for r in records if r.uid() not in existing]

    payload = [(
        r.uid(), r.batch_no, r.batch_key, r.product_name, r.product_key,
        r.manufacturer, r.manufacturer_key, r.failure_text,
        json.dumps(r.failure_tags), r.recall_class, r.severity,
        r.deadline_hours, r.reporting_source, r.tested_by,
        r.reported_month, r.mfg_date, r.expiry_date, r.tab,
        1 if r.matchable else 0, now_iso,
    ) for r in fresh]

    db.executemany(
        """INSERT INTO nsq_batch
           (uid,batch_no,batch_key,product_name,product_key,manufacturer,
            manufacturer_key,failure_text,failure_tags,recall_class,severity,
            deadline_hours,reporting_source,tested_by,reported_month,mfg_date,
            expiry_date,tab,matchable,first_seen)
           VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
        payload,
    )

    # Mirror only what is new. Re-pushing all 6,000-odd records on every
    # four-hourly refresh would be pure waste - they do not change once CDSCO
    # has published them.
    if fresh:
        try:
            import mongo
            if mongo.enabled():
                uids = [r.uid() for r in fresh]
                marks = ",".join("?" for _ in uids)
                mongo.mirror_feed(
                    db.rows(f"SELECT * FROM nsq_batch WHERE uid IN ({marks})",
                            tuple(uids)))
        except Exception:
            pass

    return len(fresh)
