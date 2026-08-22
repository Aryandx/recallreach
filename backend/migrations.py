"""
Schema migrations.

The original schema was created entirely with CREATE TABLE IF NOT EXISTS, which
works exactly once. It creates missing tables and then silently does nothing to
tables that already exist - so adding a column ships fine on a developer's fresh
database and quietly fails on every deployed one, with no error to notice. The
first symptom is a query failing in production against a column that "obviously"
exists.

This adds an ordered, recorded migration list. Each step runs once, in order,
and is recorded in schema_version. Steps are also written to be individually
idempotent (add_column checks first), so a half-applied migration on a database
that died mid-run recovers rather than wedging.

Adding a migration:
    1. Append a (version, description, function) tuple to MIGRATIONS.
    2. Never edit or renumber an existing entry - a deployed database has
       already recorded it and will not run it again.
"""

from __future__ import annotations

from datetime import datetime, timezone

from db import db


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


# --- introspection ----------------------------------------------------------

def columns(table: str) -> set[str]:
    """Column names for a table, on either backend."""
    if db.is_pg:
        rows = db.rows(
            "SELECT column_name AS name FROM information_schema.columns "
            "WHERE table_name = ?", (table,))
    else:
        rows = db.rows(f"PRAGMA table_info({table})")
    return {r["name"] for r in rows}


def tables() -> set[str]:
    if db.is_pg:
        rows = db.rows("SELECT tablename AS name FROM pg_tables "
                       "WHERE schemaname = 'public'")
    else:
        rows = db.rows("SELECT name FROM sqlite_master WHERE type = 'table'")
    return {r["name"] for r in rows}


def add_column(table: str, column: str, ddl: str) -> bool:
    """
    Add a column only if it is absent. Returns True when it actually ran.

    SQLite has no ADD COLUMN IF NOT EXISTS, and Postgres only gained it
    recently, so the check is done explicitly rather than relying on either.
    """
    if table not in tables():
        return False
    if column in columns(table):
        return False
    db.execute(f"ALTER TABLE {table} ADD COLUMN {column} {ddl}")
    return True


def add_index(name: str, table: str, cols: str) -> bool:
    if table not in tables():
        return False
    db.execute(f"CREATE INDEX IF NOT EXISTS {name} ON {table}({cols})")
    return True


# --- migration steps --------------------------------------------------------
#
# Version 1 is the baseline: everything db.SCHEMA creates. It is recorded rather
# than executed, because init_schema() has already run by this point.

def _m1_baseline() -> None:
    pass


def _m2_matchable_flag() -> None:
    """The placeholder-batch guard. Present in SCHEMA, absent on older databases."""
    add_column("nsq_batch", "matchable", "INTEGER DEFAULT 1")
    add_index("idx_nsq_matchable", "nsq_batch", "matchable")


def _m3_auth_tables() -> None:
    """Multi-tenant auth arrived after the first deployments."""
    add_column("app_user", "external_id", "TEXT")
    add_column("app_user", "last_login", "TEXT")
    add_column("app_user", "disabled", "INTEGER DEFAULT 0")
    add_index("idx_user_external", "app_user", "external_id")
    add_index("idx_session_expiry", "session", "expires_at")


def _m4_query_indexes() -> None:
    """
    Indexes for the paginated list endpoints. Without these, ordering alerts by
    severity and deadline is a full scan on every page request.
    """
    add_index("idx_alert_lookup", "alert", "pharmacy_id, status, deadline_at")
    add_index("idx_inv_lookup", "inventory", "pharmacy_id, status")
    add_index("idx_ledger_time", "ledger", "pharmacy_id, id")
    add_index("idx_import_time", "import_run", "pharmacy_id, id")


MIGRATIONS: list[tuple[int, str, callable]] = [
    (1, "baseline schema", _m1_baseline),
    (2, "nsq_batch.matchable placeholder guard", _m2_matchable_flag),
    (3, "authentication columns and indexes", _m3_auth_tables),
    (4, "indexes for paginated queries", _m4_query_indexes),
]

LATEST = max(v for v, _d, _f in MIGRATIONS)


# --- runner -----------------------------------------------------------------

def _ensure_version_table() -> None:
    db.execute("""
        CREATE TABLE IF NOT EXISTS schema_version (
            version     INTEGER PRIMARY KEY,
            description TEXT,
            applied_at  TEXT
        )""")


def current_version() -> int:
    _ensure_version_table()
    row = db.row("SELECT MAX(version) AS v FROM schema_version")
    return (row or {}).get("v") or 0


def apply_pending(verbose: bool = False) -> list[tuple[int, str]]:
    """Run every migration newer than the recorded version. Returns what ran."""
    _ensure_version_table()
    at = current_version()
    applied: list[tuple[int, str]] = []

    for version, description, step in MIGRATIONS:
        if version <= at:
            continue
        step()
        db.execute(
            "INSERT INTO schema_version (version, description, applied_at) "
            "VALUES (?,?,?)", (version, description, _now()))
        applied.append((version, description))
        if verbose:
            print(f"  migrated {version}: {description}", flush=True)

    return applied


def status() -> dict:
    return {
        "current": current_version(),
        "latest": LATEST,
        "pending": [
            {"version": v, "description": d}
            for v, d, _f in MIGRATIONS if v > current_version()
        ],
        "history": db.rows(
            "SELECT version, description, applied_at FROM schema_version "
            "ORDER BY version"),
    }


if __name__ == "__main__":
    db.init_schema()
    print(f"schema at version {current_version()}, latest is {LATEST}")
    ran = apply_pending(verbose=True)
    print(f"applied {len(ran)} migration(s); now at {current_version()}")
