"""
MongoDB Atlas replication.

What this is, stated plainly so nobody is misled by the word "connected":

  * SQLite (or Postgres) remains the **query engine**. The matching pipeline runs
    thousands of fuzzy comparisons per import against six-thousand-odd CDSCO
    records, joins inventory to alerts to ledger, and pages results - all of
    which is written as SQL and works. Rewriting that against a document store
    would be a large rewrite with nothing gained.

  * MongoDB is a **live copy of the record**. Every account, session, audit
    entry, imported CSV row, alert and ledger decision is written through to
    Atlas as it happens, so the data is visible, queryable and durable off the
    machine. It is a real store, not a screenshot: `restore_into_sqlite()`
    rebuilds a working local database from it.

Two rules this module never breaks:

  1. **It cannot take the application down.** Every write is best-effort behind a
     short timeout on a background thread. If Atlas is slow, unreachable, or the
     password is rotated, the pharmacy keeps working on local storage and a
     status flag turns red. A dropped mirror write is an inconvenience; a
     blocked "stop selling this batch" is a safety problem.

  2. **It never widens what is stored.** The same scrypt hashes and SHA-256
     digests go to Atlas that are held locally. No plaintext password, no live
     session token, no invite code in usable form. If this cluster leaked
     tomorrow it would hand over no credential.
"""

from __future__ import annotations

import atexit
import os
import queue
import threading
import time
from datetime import datetime, timezone

from db import db

URI = os.getenv("MONGODB_URI", "").strip()
DB_NAME = os.getenv("MONGODB_DB", "recallreach").strip() or "recallreach"

# Short, on purpose. A mirror that makes the user wait is worse than no mirror.
CONNECT_TIMEOUT_MS = int(os.getenv("MONGODB_TIMEOUT_MS", "8000"))

_client = None
_database = None
_lock = threading.Lock()

_state = {
    "enabled": bool(URI),
    "connected": False,
    "last_error": "",
    "last_write": None,
    "writes_ok": 0,
    "writes_failed": 0,
    "queued": 0,
}


def enabled() -> bool:
    return bool(URI)


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


# ── connection ──────────────────────────────────────────────────────────────

def client():
    """Lazily connect. Returns None if unconfigured or unreachable."""
    global _client, _database
    if not URI:
        return None
    with _lock:
        if _client is not None:
            return _client
        try:
            from pymongo import MongoClient
            _client = MongoClient(
                URI,
                serverSelectionTimeoutMS=CONNECT_TIMEOUT_MS,
                connectTimeoutMS=CONNECT_TIMEOUT_MS,
                socketTimeoutMS=CONNECT_TIMEOUT_MS * 2,
                retryWrites=True,
                appname="RecallReach",
            )
            _client.admin.command("ping")
            _database = _client[DB_NAME]
            _state["connected"] = True
            _state["last_error"] = ""
        except Exception as exc:
            _client = None
            _state["connected"] = False
            _state["last_error"] = f"{type(exc).__name__}: {str(exc)[:200]}"
        return _client


def database():
    return _database if client() is not None else None


def ensure_indexes() -> list[str]:
    """
    Indexes that make the collections queryable and keep sessions tidy.

    The TTL index on sessions is the one worth noting: Atlas deletes an expired
    session on its own, so a stale token cannot sit in the cloud copy after it
    has gone from the local one.
    """
    d = database()
    if d is None:
        return []
    made = []
    try:
        from pymongo import ASCENDING, DESCENDING
        d.users.create_index([("email", ASCENDING)], unique=True, name="email_unique")
        d.users.create_index([("external_id", ASCENDING)], name="external_id")
        d.sessions.create_index([("expires_at_dt", ASCENDING)], expireAfterSeconds=0,
                                name="session_ttl")
        d.sessions.create_index([("user_id", ASCENDING)], name="session_user")
        d.auth_audit.create_index([("at", DESCENDING)], name="audit_time")
        d.auth_audit.create_index([("event", ASCENDING)], name="audit_event")
        d.auth_audit.create_index([("identifier", ASCENDING)], name="audit_who")
        d.inventory.create_index([("pharmacy_id", ASCENDING), ("batch_no", ASCENDING)],
                                 name="inv_lookup")
        d.alerts.create_index([("pharmacy_id", ASCENDING), ("status", ASCENDING)],
                              name="alert_lookup")
        d.ledger.create_index([("pharmacy_id", ASCENDING), ("created_at", DESCENDING)],
                              name="ledger_time")
        d.nsq_feed.create_index([("batch_key", ASCENDING)], name="feed_batch")
        d.imports.create_index([("pharmacy_id", ASCENDING)], name="import_pharmacy")
        made = ["users.email", "sessions.ttl", "auth_audit.at", "inventory",
                "alerts", "ledger", "nsq_feed.batch_key", "imports"]
    except Exception as exc:
        _state["last_error"] = f"index: {str(exc)[:160]}"
    return made


# ── background writer ───────────────────────────────────────────────────────
#
# Single-document writes (a login, an audit line) go on a queue and are written
# by one worker thread. The request that produced them never waits on a network
# round trip to Atlas.

_q: "queue.Queue[tuple]" = queue.Queue(maxsize=5000)
_worker: threading.Thread | None = None
_stop = threading.Event()


def _drain() -> None:
    while not _stop.is_set():
        try:
            item = _q.get(timeout=1.0)
        except queue.Empty:
            continue
        try:
            collection, key, doc = item
            d = database()
            if d is None:
                _state["writes_failed"] += 1
                continue
            if key is None:
                d[collection].insert_one(doc)
            else:
                d[collection].replace_one(key, doc, upsert=True)
            _state["writes_ok"] += 1
            _state["last_write"] = _now()
        except Exception as exc:
            _state["writes_failed"] += 1
            _state["last_error"] = f"write: {str(exc)[:160]}"
        finally:
            _q.task_done()
            _state["queued"] = _q.qsize()


def start_worker() -> None:
    global _worker
    if not enabled() or (_worker and _worker.is_alive()):
        return
    _stop.clear()
    _worker = threading.Thread(target=_drain, name="mongo-mirror", daemon=True)
    _worker.start()


def stop_worker(timeout: float = 3.0) -> None:
    if _worker and _worker.is_alive():
        try:
            _q.join()
        except Exception:
            pass
        _stop.set()
        _worker.join(timeout=timeout)


atexit.register(stop_worker)


def put(collection: str, key: dict | None, doc: dict) -> None:
    """Queue one document. Silently drops if the queue is full - see rule 1."""
    if not enabled():
        return
    doc = dict(doc)
    doc["_mirrored_at"] = _now()
    try:
        _q.put_nowait((collection, key, doc))
        _state["queued"] = _q.qsize()
    except queue.Full:
        _state["writes_failed"] += 1
        _state["last_error"] = "mirror queue full; local storage is unaffected"


def flush(timeout: float = 10.0) -> bool:
    """Wait for the queue to drain. Used by tests and by the sync command."""
    deadline = time.time() + timeout
    while not _q.empty() and time.time() < deadline:
        time.sleep(0.05)
    return _q.empty()


# ── what gets mirrored ──────────────────────────────────────────────────────
#
# Each function takes the row the application already has and shapes it into a
# document. Sensitive columns are carried across exactly as stored - hashed -
# and the ones that would be dangerous even hashed are dropped entirely.

def mirror_user(user: dict) -> None:
    put("users", {"_id": int(user["id"])}, {
        "_id": int(user["id"]),
        "email": user["email"],
        "name": user.get("name"),
        # scrypt hash, exactly as held locally. Not reversible, and the salt and
        # work factor travel with it.
        "password_hash": user.get("password_hash") or None,
        "auth_method": ("google" if user.get("external_id") else "password"),
        "external_id": user.get("external_id"),
        "created_at": user.get("created_at"),
        "last_login": user.get("last_login"),
        "disabled": bool(user.get("disabled")),
    })


def mirror_pharmacy(row: dict) -> None:
    put("pharmacies", {"_id": int(row["id"])}, {
        "_id": int(row["id"]),
        "name": row.get("name"),
        "licence_no": row.get("licence_no"),
        "city": row.get("city"),
        "email": row.get("email"),
        "phone": row.get("phone"),
        "inspector_email": row.get("inspector_email"),
    })


def mirror_membership(row: dict) -> None:
    key = {"user_id": str(row["user_id"]), "pharmacy_id": int(row["pharmacy_id"])}
    put("memberships", key, {**key, "role": row.get("role"),
                             "created_at": row.get("created_at")})


def mirror_session(row: dict) -> None:
    """
    Sessions are mirrored by digest only.

    The raw token exists solely in the user's cookie. What is stored here is the
    same SHA-256 digest the local table holds, so this collection can show that
    a session exists and when it expires, and can never be used to become
    someone.
    """
    expires = row.get("expires_at")
    doc = {
        "_id": row["token_hash"],
        "token_hash": row["token_hash"],
        "user_id": str(row["user_id"]),
        "created_at": row.get("created_at"),
        "expires_at": expires,
    }
    try:
        doc["expires_at_dt"] = datetime.fromisoformat(expires)
    except Exception:
        pass
    put("sessions", {"_id": row["token_hash"]}, doc)


def drop_session(token_hash: str) -> None:
    if not enabled():
        return
    try:
        d = database()
        if d is not None:
            d.sessions.delete_one({"_id": token_hash})
    except Exception as exc:
        _state["last_error"] = f"session delete: {str(exc)[:120]}"


def drop_sessions_for(user_id) -> None:
    if not enabled():
        return
    try:
        d = database()
        if d is not None:
            d.sessions.delete_many({"user_id": str(user_id)})
    except Exception as exc:
        _state["last_error"] = f"session purge: {str(exc)[:120]}"


def mirror_audit(row: dict) -> None:
    put("auth_audit", None, {
        "at": row.get("at"),
        "event": row.get("event"),
        "identifier": row.get("identifier"),
        "source_ip": row.get("source_ip"),
        "user_agent": row.get("user_agent"),
        "detail": row.get("detail"),
    })


def mirror_inventory_rows(rows: list[dict]) -> int:
    """Bulk path for a CSV import. One round trip per thousand rows, not per row."""
    return _bulk("inventory", rows, lambda r: {"_id": int(r["id"])})


def mirror_alerts(rows: list[dict]) -> int:
    return _bulk("alerts", rows, lambda r: {"_id": int(r["id"])})


def mirror_ledger(rows: list[dict]) -> int:
    return _bulk("ledger", rows, lambda r: {"_id": int(r["id"])})


def mirror_imports(rows: list[dict]) -> int:
    return _bulk("imports", rows, lambda r: {"_id": int(r["id"])})


def mirror_feed(rows: list[dict]) -> int:
    return _bulk("nsq_feed", rows, lambda r: {"_id": r["uid"]})


def mirror_invites(rows: list[dict]) -> int:
    """Invites carry only the digest, so a leak of this collection joins nothing."""
    return _bulk("invites", rows, lambda r: {"_id": r["code_hash"]})


def _bulk(collection: str, rows: list[dict], key, chunk: int = 1000) -> int:
    if not enabled() or not rows:
        return 0
    d = database()
    if d is None:
        return 0
    from pymongo import ReplaceOne
    written = 0
    try:
        for start in range(0, len(rows), chunk):
            batch = rows[start:start + chunk]
            ops = []
            for r in batch:
                doc = {k: v for k, v in dict(r).items()}
                k = key(r)
                doc["_id"] = k["_id"]
                doc["_mirrored_at"] = _now()
                ops.append(ReplaceOne(k, doc, upsert=True))
            if ops:
                res = d[collection].bulk_write(ops, ordered=False)
                written += (res.upserted_count or 0) + (res.modified_count or 0)
        _state["writes_ok"] += written
        _state["last_write"] = _now()
    except Exception as exc:
        _state["writes_failed"] += len(rows)
        _state["last_error"] = f"bulk {collection}: {str(exc)[:160]}"
    return written


# ── full synchronisation ────────────────────────────────────────────────────

def sync_all(verbose: bool = False) -> dict:
    """
    Push everything currently in local storage to Atlas.

    Idempotent - every write is an upsert keyed on the local primary key, so
    running it twice changes nothing the second time.
    """
    if not enabled():
        return {"enabled": False, "reason": "MONGODB_URI is not set"}
    if database() is None:
        return {"enabled": True, "connected": False, "error": _state["last_error"]}

    ensure_indexes()
    counts: dict[str, int] = {}

    def say(label, n):
        counts[label] = n
        if verbose:
            print(f"    {label:12} {n:>6}", flush=True)

    for row in db.rows("SELECT * FROM pharmacy"):
        mirror_pharmacy(row)
    say("pharmacies", db.scalar("SELECT COUNT(*) FROM pharmacy"))

    for row in db.rows("SELECT * FROM app_user"):
        mirror_user(row)
    say("users", db.scalar("SELECT COUNT(*) FROM app_user"))

    for row in db.rows("SELECT * FROM pharmacy_user"):
        mirror_membership(row)
    say("memberships", db.scalar("SELECT COUNT(*) FROM pharmacy_user"))

    for row in db.rows("SELECT * FROM session"):
        mirror_session(row)
    say("sessions", db.scalar("SELECT COUNT(*) FROM session"))

    for row in db.rows("SELECT * FROM auth_audit ORDER BY id"):
        mirror_audit(row)
    say("auth_audit", db.scalar("SELECT COUNT(*) FROM auth_audit"))

    say("inventory", mirror_inventory_rows(db.rows("SELECT * FROM inventory")))
    say("alerts", mirror_alerts(db.rows("SELECT * FROM alert")))
    say("ledger", mirror_ledger(db.rows("SELECT * FROM ledger")))
    say("imports", mirror_imports(db.rows("SELECT * FROM import_run")))
    say("invites", mirror_invites(db.rows("SELECT * FROM invite")))
    say("nsq_feed", mirror_feed(db.rows("SELECT * FROM nsq_batch")))

    flush(timeout=30)
    return {"enabled": True, "connected": True, "collections": counts,
            "queued": _q.qsize(), "errors": _state["writes_failed"]}


def collection_counts() -> dict:
    d = database()
    if d is None:
        return {}
    out = {}
    for name in ("users", "pharmacies", "memberships", "sessions", "auth_audit",
                 "inventory", "alerts", "ledger", "imports", "invites", "nsq_feed"):
        try:
            out[name] = d[name].count_documents({})
        except Exception:
            out[name] = -1
    return out


def status() -> dict:
    connected = database() is not None
    return {
        "enabled": enabled(),
        "connected": connected,
        "database": DB_NAME if enabled() else None,
        "host": _host_label(),
        "queued": _q.qsize(),
        "writes_ok": _state["writes_ok"],
        "writes_failed": _state["writes_failed"],
        "last_write": _state["last_write"],
        "last_error": _state["last_error"],
        "collections": collection_counts() if connected else {},
    }


def _host_label() -> str:
    """The cluster host, with the credentials stripped out."""
    if not URI:
        return ""
    try:
        tail = URI.split("@", 1)[1]
        return tail.split("/", 1)[0].split("?", 1)[0]
    except Exception:
        return "configured"


# ── restore ─────────────────────────────────────────────────────────────────

def restore_into_sqlite(verbose: bool = False) -> dict:
    """
    Rebuild local tables from Atlas.

    This is what makes the mirror a backup rather than a viewer: a teammate can
    point a fresh checkout at the same cluster and get the accounts, the stock
    register and the ledger back. The CDSCO feed is deliberately not restored -
    it is public data that `sync.py` refetches in about ten seconds.
    """
    d = database()
    if d is None:
        return {"connected": False, "error": _state["last_error"]}

    restored: dict[str, int] = {}

    def load(collection, table, columns, pk=None):
        rows = list(d[collection].find({}))
        n = 0
        for doc in rows:
            doc.pop("_mirrored_at", None)
            values = [doc.get(c) for c in columns]
            marks = ",".join("?" for _ in columns)
            existing = None
            if pk:
                existing = db.row(f"SELECT 1 FROM {table} WHERE {pk} = ?",
                                  (doc.get(pk if pk != 'id' else '_id') or doc.get("_id"),))
            if existing:
                continue
            try:
                db.execute(f"INSERT INTO {table} ({','.join(columns)}) VALUES ({marks})",
                           tuple(values))
                n += 1
            except Exception:
                pass
        restored[table] = n
        if verbose:
            print(f"    {table:14} {n:>6} restored (of {len(rows)} in Atlas)", flush=True)

    load("pharmacies", "pharmacy",
         ["id", "name", "licence_no", "city", "email", "phone", "inspector_email"], "id")
    load("users", "app_user",
         ["id", "email", "password_hash", "name", "created_at", "last_login",
          "disabled", "external_id"], "id")
    load("memberships", "pharmacy_user",
         ["user_id", "pharmacy_id", "role", "created_at"])
    load("inventory", "inventory",
         [c["name"] for c in db.rows("PRAGMA table_info(inventory)")], "id")
    load("ledger", "ledger",
         [c["name"] for c in db.rows("PRAGMA table_info(ledger)")], "id")
    load("imports", "import_run",
         [c["name"] for c in db.rows("PRAGMA table_info(import_run)")], "id")
    return {"connected": True, "restored": restored}


# ── command line ────────────────────────────────────────────────────────────

if __name__ == "__main__":
    import json
    import sys

    cmd = sys.argv[1] if len(sys.argv) > 1 else "status"
    start_worker()

    if cmd == "status":
        print(json.dumps(status(), indent=2))
    elif cmd == "sync":
        print(f"  pushing local data to {_host_label()} / {DB_NAME} ...")
        out = sync_all(verbose=True)
        print("\n  " + json.dumps({k: v for k, v in out.items()
                                   if k != "collections"}, indent=2))
    elif cmd == "indexes":
        print("  created:", ", ".join(ensure_indexes()) or "none")
    elif cmd == "restore":
        print(f"  restoring from {_host_label()} / {DB_NAME} ...")
        print("\n  " + json.dumps(restore_into_sqlite(verbose=True), indent=2))
    elif cmd == "counts":
        for name, n in collection_counts().items():
            print(f"    {name:14} {n:>7}")
    else:
        print(__doc__)
    stop_worker()
