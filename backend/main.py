"""
NSQ.GUARD HTTP API.

Serves the operator UI, exposes the pipeline, and streams live updates.

Tenant safety rule, applied without exception: every route that touches
pharmacy data takes its pharmacy id from the URL, then checks it against the
authenticated principal's memberships before running a query. A path parameter
is a request from the client, not a fact. `require_member` and `require_writer`
are the only two ways to obtain a pharmacy id, so a new route cannot
accidentally skip the check.
"""

from __future__ import annotations

import asyncio
import json
import os
import sys
from contextlib import asynccontextmanager
from pathlib import Path

BACKEND = Path(__file__).resolve().parent
sys.path.insert(0, str(BACKEND))

from fastapi import (Body, Depends, FastAPI, File, Form, Header, HTTPException,
                     Query, Request, Response, UploadFile)
from fastapi.responses import (FileResponse, HTMLResponse, JSONResponse,
                               StreamingResponse)
from pydantic import BaseModel, Field

import auth as auth_mod
import csvimport
import ledger as ledger_mod
import migrations
import mailer
import stats as stats_mod
import sync as sync_mod
from auth import Principal
from db import db
from metrics import evaluate
from realtime import bus, heartbeat, scheduler

FRONTEND = BACKEND.parent / "frontend"
SAMPLES = BACKEND.parent / "samples"
MAX_UPLOAD_BYTES = 8 * 1024 * 1024


@asynccontextmanager
async def lifespan(app: FastAPI):
    db.init_schema()
    # Bring an existing database up to the current schema before anything reads
    # from it. On a fresh database this records the baseline and does nothing.
    applied = migrations.apply_pending(verbose=True)
    if applied:
        print(f"  schema migrated to v{migrations.current_version()}", flush=True)
    _bootstrap()
    scheduler.start()
    try:
        yield
    finally:
        await scheduler.stop()


app = FastAPI(title="RecallReach", version="2.0", lifespan=lifespan,
              description="CDSCO NSQ and spurious-drug batch monitoring for retail pharmacy")


def _bootstrap() -> None:
    """
    Guarantee there is a pharmacy and an account to sign in with.

    The default password is deliberately printed to the console rather than
    hidden, and it only applies to a freshly created database. A demo that
    requires reading source code to find the login is a demo that fails on
    stage.
    """
    if not db.row("SELECT id FROM pharmacy LIMIT 1"):
        db.execute(
            """INSERT INTO pharmacy (name,licence_no,city,email,phone,inspector_email)
               VALUES (?,?,?,?,?,?)""",
            ("Shree Medical Stores", "MH-RTL-20B-114923", "Pune, Maharashtra",
             "pharmacist@example.com", "+91 90000 00000", "inspector@example.gov.in"))

    pid = db.row("SELECT id FROM pharmacy ORDER BY id LIMIT 1")["id"]
    if not db.row("SELECT id FROM app_user LIMIT 1"):
        email = os.getenv("BOOTSTRAP_EMAIL", "pharmacist@example.com")
        password = os.getenv("BOOTSTRAP_PASSWORD", "pharmacist123")
        auth_mod.ensure_owner(pid, email, password, "Demo Pharmacist")
        print(f"\n  Sign in with:  {email}  /  {password}\n", flush=True)


# --- authentication dependencies -------------------------------------------

def current_principal(request: Request,
                      authorization: str | None = Header(default=None)) -> Principal:
    bearer = authorization[7:] if (authorization or "").startswith("Bearer ") else None
    p = auth_mod.resolve(request.cookies.get(auth_mod.SESSION_COOKIE), bearer)
    if not p:
        raise HTTPException(401, "sign in required")
    return p


def require_member(pharmacy_id: int,
                   principal: Principal = Depends(current_principal)) -> int:
    if not principal.can_read(pharmacy_id):
        # 404 rather than 403: telling an outsider that a pharmacy exists is
        # itself a disclosure.
        raise HTTPException(404, "pharmacy not found")
    return pharmacy_id


def require_writer(pharmacy_id: int,
                   principal: Principal = Depends(current_principal)) -> int:
    if not principal.can_read(pharmacy_id):
        raise HTTPException(404, "pharmacy not found")
    if not principal.can_write(pharmacy_id):
        raise HTTPException(403, f"your role ({principal.role_for(pharmacy_id)}) "
                                 "is read-only for this pharmacy")
    return pharmacy_id


# --- models -----------------------------------------------------------------

class Credentials(BaseModel):
    email: str
    password: str


class Registration(BaseModel):
    email: str
    password: str = Field(min_length=8)
    name: str = ""
    pharmacy_id: int | None = None
    role: str = "pharmacist"


class InventoryItem(BaseModel):
    batch_no: str = Field(min_length=1)
    product_name: str = Field(min_length=1)
    manufacturer: str = ""
    quantity: int = 0
    unit: str = "units"
    unit_price: float = 0
    expiry: str | None = None
    supplier: str | None = None


class LedgerAction(BaseModel):
    alert_id: int | None = None
    action: str
    notes: str = ""
    actor: str | None = None


class SyncRequest(BaseModel):
    fetch: bool = True
    notify: bool = False


# --- auth routes ------------------------------------------------------------

@app.post("/api/auth/login")
def login(creds: Credentials, response: Response):
    try:
        token = auth_mod.authenticate(creds.email, creds.password)
    except ValueError as exc:
        raise HTTPException(401, str(exc)) from exc
    response.set_cookie(
        auth_mod.SESSION_COOKIE, token, httponly=True, samesite="lax",
        max_age=auth_mod.SESSION_DAYS * 86400,
        secure=os.getenv("COOKIE_SECURE", "").lower() == "true",
    )
    return auth_mod.principal_from_session(token).to_dict()


@app.post("/api/auth/logout")
def logout(request: Request, response: Response):
    auth_mod.logout(request.cookies.get(auth_mod.SESSION_COOKIE, ""))
    response.delete_cookie(auth_mod.SESSION_COOKIE)
    return {"ok": True}


@app.get("/api/auth/me")
def me(principal: Principal = Depends(current_principal)):
    return principal.to_dict()


@app.get("/api/auth/config")
def auth_config():
    """Lets the sign-in page know which backends are available."""
    return {
        "supabase": auth_mod.supabase_enabled(),
        "supabase_url": auth_mod.SUPABASE_URL or None,
        "local": True,
    }


@app.post("/api/auth/register")
def register(reg: Registration, principal: Principal = Depends(current_principal)):
    """Creating accounts requires being an owner of the pharmacy being granted."""
    pid = reg.pharmacy_id or (principal.pharmacy_ids[0] if principal.pharmacy_ids else None)
    if pid is None or principal.role_for(pid) != "owner":
        raise HTTPException(403, "only an owner of that pharmacy can add users")
    try:
        uid = auth_mod.create_user(reg.email, reg.password, reg.name)
        auth_mod.grant(uid, pid, reg.role)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    return {"user_id": uid, "pharmacy_id": pid, "role": reg.role}


# --- read routes ------------------------------------------------------------

@app.get("/api/health")
def health():
    return {
        "status": "ok",
        "database": "postgres" if db.is_pg else "sqlite",
        "email_mode": mailer.mode(),
        "auth": "supabase+local" if auth_mod.supabase_enabled() else "local",
        "feed_records": db.scalar("SELECT COUNT(*) FROM nsq_batch"),
        "schema_version": migrations.current_version(),
        "scheduler": scheduler.status(),
    }


@app.get("/api/pharmacy/{pharmacy_id}")
def get_pharmacy(pharmacy_id: int = Depends(require_member)):
    return db.row("SELECT * FROM pharmacy WHERE id = ?", (pharmacy_id,))


@app.get("/api/pharmacy/{pharmacy_id}/overview")
def overview(pharmacy_id: int = Depends(require_member)):
    counts = db.row(
        """SELECT
             (SELECT COUNT(*) FROM inventory
                WHERE pharmacy_id=? AND status='ON_SHELF')                      AS lines,
             (SELECT COALESCE(SUM(quantity),0) FROM inventory
                WHERE pharmacy_id=? AND status='ON_SHELF')                      AS units,
             (SELECT COUNT(*) FROM alert WHERE pharmacy_id=? AND status='OPEN') AS open_alerts,
             (SELECT COUNT(*) FROM alert WHERE pharmacy_id=? AND status='OPEN'
                AND severity='CRITICAL')                                        AS critical,
             (SELECT COUNT(*) FROM alert WHERE pharmacy_id=? AND status='OPEN'
                AND band='REVIEW')                                              AS needs_review,
             (SELECT COUNT(*) FROM ledger WHERE pharmacy_id=?)                  AS ledger_entries
        """, (pharmacy_id,) * 6)
    value = db.row(
        """SELECT COALESCE(SUM(i.quantity*i.unit_price),0) AS at_risk
           FROM alert a JOIN inventory i ON i.id=a.inventory_id
           WHERE a.pharmacy_id=? AND a.status='OPEN'""", (pharmacy_id,))
    return {
        **counts,
        "value_at_risk": round(float(value["at_risk"] or 0), 2),
        "feed_records": db.scalar("SELECT COUNT(*) FROM nsq_batch"),
        "last_sync": db.row("SELECT * FROM sync_run ORDER BY id DESC LIMIT 1"),
        "email_mode": mailer.mode(),
        "scheduler": scheduler.status(),
    }


@app.get("/api/pharmacy/{pharmacy_id}/alerts")
def list_alerts(status: str = "OPEN",
                limit: int = Query(200, ge=1, le=1000),
                offset: int = Query(0, ge=0),
                pharmacy_id: int = Depends(require_member)):
    """
    Alerts, newest-and-most-urgent first.

    Paginated because an unbounded list is a latent outage: a chain branch with
    fifty thousand lines would ask the browser to render every alert at once.
    The total is returned alongside so a client can show "showing N of M"
    without a second round trip.
    """
    clause = "" if status.upper() == "ALL" else "AND a.status = ?"
    base = (pharmacy_id,) if status.upper() == "ALL" else (pharmacy_id, status.upper())

    total = db.scalar(
        f"SELECT COUNT(*) FROM alert a WHERE a.pharmacy_id = ? {clause}", base)

    rows = db.rows(
        f"""SELECT a.*, i.batch_no, i.product_name, i.manufacturer, i.quantity,
                   i.unit, i.unit_price, i.expiry, i.supplier,
                   n.failure_text, n.failure_tags, n.reporting_source,
                   n.tested_by, n.reported_month, n.tab
            FROM alert a
            JOIN inventory i ON i.id = a.inventory_id
            JOIN nsq_batch n ON n.uid = a.nsq_uid
            WHERE a.pharmacy_id = ? {clause}
            ORDER BY CASE a.severity WHEN 'CRITICAL' THEN 0 WHEN 'HIGH' THEN 1
                     ELSE 2 END, a.deadline_at
            LIMIT ? OFFSET ?""", base + (limit, offset))
    for r in rows:
        r["failure_tags"] = json.loads(r.get("failure_tags") or "[]")
        r["reasons"] = json.loads(r.get("reasons") or "[]")
    return {"total": total, "limit": limit, "offset": offset, "items": rows}


@app.get("/api/pharmacy/{pharmacy_id}/inventory")
def list_inventory(q: str = "",
                   limit: int = Query(300, ge=1, le=2000),
                   offset: int = Query(0, ge=0),
                   pharmacy_id: int = Depends(require_member)):
    """
    Shelf lines. Search is applied in SQL rather than in the browser so a large
    register does not have to be shipped over the wire to be filtered.
    """
    where, params = "WHERE i.pharmacy_id = ?", [pharmacy_id]
    if q:
        where += (" AND (UPPER(i.product_name) LIKE ? OR UPPER(i.batch_no) LIKE ?"
                  " OR UPPER(i.manufacturer) LIKE ?)")
        params += [f"%{q.upper()}%"] * 3

    total = db.scalar(f"SELECT COUNT(*) FROM inventory i {where}", tuple(params))
    rows = db.rows(
        f"""SELECT i.*, (SELECT COUNT(*) FROM alert a
                           WHERE a.inventory_id = i.id AND a.status = 'OPEN')
                        AS open_alerts
            FROM inventory i {where}
            ORDER BY i.id DESC LIMIT ? OFFSET ?""", tuple(params + [limit, offset]))

    totals = db.row(
        f"""SELECT COUNT(*) AS lines, COALESCE(SUM(i.quantity),0) AS units,
                   COALESCE(SUM(i.quantity * i.unit_price),0) AS value
            FROM inventory i {where} AND i.status = 'ON_SHELF'""", tuple(params))

    return {"total": total, "limit": limit, "offset": offset,
            "totals": totals, "items": rows}


@app.get("/api/pharmacy/{pharmacy_id}/stats")
def pharmacy_statistics(pharmacy_id: int = Depends(require_member)):
    return stats_mod.everything(pharmacy_id)


@app.get("/api/feed")
def feed(q: str = "", limit: int = Query(60, le=500),
         _p: Principal = Depends(current_principal)):
    if q:
        like = f"%{q.upper()}%"
        return db.rows(
            """SELECT * FROM nsq_batch
               WHERE UPPER(batch_no) LIKE ? OR UPPER(product_name) LIKE ?
                  OR UPPER(manufacturer) LIKE ?
               ORDER BY reported_month DESC LIMIT ?""", (like, like, like, limit))
    return db.rows(
        "SELECT * FROM nsq_batch ORDER BY reported_month DESC, uid LIMIT ?", (limit,))


@app.get("/api/pharmacy/{pharmacy_id}/ledger")
def get_ledger(limit: int = Query(300, ge=1, le=2000),
               offset: int = Query(0, ge=0),
               pharmacy_id: int = Depends(require_member)):
    total = db.scalar("SELECT COUNT(*) FROM ledger WHERE pharmacy_id = ?", (pharmacy_id,))
    return {"total": total, "limit": limit, "offset": offset,
            "items": ledger_mod.entries(pharmacy_id, limit, offset)}


@app.get("/api/pharmacy/{pharmacy_id}/ledger/export", response_class=HTMLResponse)
def export_ledger(pharmacy_id: int = Depends(require_member)):
    return HTMLResponse(ledger_mod.export_html(pharmacy_id))


@app.get("/api/metrics")
def matching_metrics(n: int = Query(40, ge=10, le=200),
                     _p: Principal = Depends(current_principal)):
    records = sync_mod.load_feed_from_db()
    if not records:
        raise HTTPException(409, "feed is empty - run a sync first")
    return evaluate(records, n_per_group=n)


# --- real-time stream -------------------------------------------------------

@app.get("/api/stream")
async def stream(request: Request, principal: Principal = Depends(current_principal)):
    allowed = set(principal.pharmacy_ids)

    async def gen():
        async for queue in bus.subscribe(allowed):
            async for chunk in heartbeat(queue):
                if await request.is_disconnected():
                    break
                yield chunk

    return StreamingResponse(gen(), media_type="text/event-stream", headers={
        "Cache-Control": "no-cache",
        "Connection": "keep-alive",
        # nginx buffers SSE into uselessness unless told not to.
        "X-Accel-Buffering": "no",
    })


# --- write routes -----------------------------------------------------------

@app.post("/api/pharmacy/{pharmacy_id}/inventory")
async def add_inventory(items: list[InventoryItem],
                        pharmacy_id: int = Depends(require_writer)):
    from datetime import datetime, timezone
    now = datetime.now(timezone.utc).isoformat(timespec="seconds")
    db.executemany(
        """INSERT INTO inventory
           (pharmacy_id,batch_no,product_name,manufacturer,quantity,unit,
            unit_price,expiry,supplier,added_at,status)
           VALUES (?,?,?,?,?,?,?,?,?,?,'ON_SHELF')""",
        [(pharmacy_id, i.batch_no, i.product_name, i.manufacturer, i.quantity,
          i.unit, i.unit_price, i.expiry, i.supplier, now) for i in items])

    records = sync_mod.load_feed_from_db()
    opened = sync_mod.screen_pharmacy(pharmacy_id, records) if records else 0
    await bus.publish("inventory_changed", {"added": len(items), "alerts_opened": opened},
                      pharmacy_id=pharmacy_id)
    return {"added": len(items), "alerts_opened": opened}


@app.post("/api/pharmacy/{pharmacy_id}/import/preview")
async def import_preview(file: UploadFile = File(...),
                         pharmacy_id: int = Depends(require_writer)):
    raw = await file.read()
    if len(raw) > MAX_UPLOAD_BYTES:
        raise HTTPException(413, "file is larger than 8 MB")
    parsed = csvimport.parse(raw, file.filename or "upload.csv")
    # The preview can be large; the client only renders a sample.
    return {**parsed, "rows": parsed["rows"][:200],
            "total_rows": len(parsed["rows"]),
            "problems": parsed["problems"][:100]}


@app.post("/api/pharmacy/{pharmacy_id}/import/commit")
async def import_commit(file: UploadFile = File(...),
                        replace: bool = Form(False),
                        principal: Principal = Depends(current_principal),
                        pharmacy_id: int = Depends(require_writer)):
    raw = await file.read()
    if len(raw) > MAX_UPLOAD_BYTES:
        raise HTTPException(413, "file is larger than 8 MB")
    parsed = csvimport.parse(raw, file.filename or "upload.csv")
    try:
        result = csvimport.commit(pharmacy_id, parsed, principal.name or principal.email,
                                  file.filename or "upload.csv", replace)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc

    await bus.publish("import_finished", result, pharmacy_id=pharmacy_id)
    if result["alerts_opened"]:
        await bus.publish("alerts_changed", {"opened": result["alerts_opened"]},
                          pharmacy_id=pharmacy_id)
    return result


@app.post("/api/pharmacy/{pharmacy_id}/ledger")
async def post_ledger(action: LedgerAction,
                      principal: Principal = Depends(current_principal),
                      pharmacy_id: int = Depends(require_writer)):
    # The actor is taken from the session, not from the request body. A register
    # whose author can be set by the caller is not evidence of anything.
    actor = principal.name or principal.email
    try:
        entry = ledger_mod.record_action(pharmacy_id, action.alert_id,
                                         action.action, actor, action.notes)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    await bus.publish("ledger_entry",
                      {"action": entry["action"], "batch_no": entry["batch_no"],
                       "actor": actor}, pharmacy_id=pharmacy_id)
    await bus.publish("alerts_changed", {"reason": "action recorded"},
                      pharmacy_id=pharmacy_id)
    return entry


@app.post("/api/sync")
async def post_sync(req: SyncRequest = Body(default=SyncRequest()),
                    _p: Principal = Depends(current_principal)):
    await bus.publish("sync_started", {"trigger": "manual"})
    result = await asyncio.to_thread(sync_mod.run_sync, req.fetch, req.notify)
    await bus.publish("sync_finished", {
        "ok": result["ok"], "records": result.get("clean_records"),
        "new_records": result.get("new_records"),
        "alerts_opened": result.get("alerts_opened"),
        "seconds": result.get("coverage", {}).get("fetch_seconds"),
    })
    if result.get("alerts_opened"):
        await bus.publish("alerts_changed", {"opened": result["alerts_opened"]})
    return JSONResponse(result, status_code=200 if result["ok"] else 500)


@app.post("/api/pharmacy/{pharmacy_id}/notify")
def post_notify(pharmacy_id: int = Depends(require_writer)):
    return sync_mod.notify_pharmacy(pharmacy_id)


@app.get("/api/samples/{name}")
def sample_csv(name: str):
    """Serve a bundled example register. Name is whitelisted, not joined blindly."""
    allowed = {"purchase_register.csv", "pharmacy_inventory_full.csv",
               "pharmacy_inventory_large.csv", "pharmacy_inventory_2k.csv"}
    if name not in allowed:
        raise HTTPException(404, "no such sample")
    path = SAMPLES / name
    if not path.exists():
        raise HTTPException(404, "sample not found")
    return FileResponse(path, media_type="text/csv", filename=name)


# --- static frontend --------------------------------------------------------

@app.get("/", response_class=HTMLResponse)
def index():
    page = FRONTEND / "index.html"
    return HTMLResponse(page.read_text(encoding="utf-8")) if page.exists() \
        else HTMLResponse("<h1>NSQ.GUARD</h1><p>Frontend missing.</p>")


@app.get("/app.js")
def appjs():
    return FileResponse(FRONTEND / "app.js", media_type="application/javascript")


@app.get("/theme.css")
def theme():
    return FileResponse(FRONTEND / "theme.css", media_type="text/css")


if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host="127.0.0.1", port=8000)
