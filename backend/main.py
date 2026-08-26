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
                               RedirectResponse, StreamingResponse)
from pydantic import BaseModel, Field

import auth as auth_mod
import csvimport
import ledger as ledger_mod
import migrations
import oauth
import mongo
import security
import signup as signup_mod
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

    # The MongoDB mirror runs on its own thread so no request ever waits on a
    # network round trip to Atlas. Absent configuration this is a no-op.
    if mongo.enabled():
        mongo.start_worker()
        if mongo.database() is not None:
            mongo.ensure_indexes()
            print(f"  MongoDB mirror -> {mongo._host_label()}/{mongo.DB_NAME}",
                  flush=True)
        else:
            print(f"  MongoDB configured but unreachable: {mongo._state['last_error'][:90]}",
                  flush=True)

    scheduler.start()
    try:
        yield
    finally:
        await scheduler.stop()
        # Drain the mirror queue before exiting, so a write that was in flight
        # when the server stopped still reaches Atlas.
        if mongo.enabled():
            mongo.stop_worker()


app = FastAPI(title="RecallReach", version="2.0", lifespan=lifespan,
              description="CDSCO NSQ and spurious-drug batch monitoring for retail pharmacy")


@app.middleware("http")
async def _guard(request: Request, call_next):
    """
    Outer request guard: rate limit, then security headers on the way out.

    The SSE stream is exempt from the counter because it is one long-lived
    request, not repeated traffic - counting it would let a single open
    dashboard exhaust the window.
    """
    path = request.url.path
    if path != "/api/stream":
        allowed, retry = security.api_limiter.check(security.client_ip(request))
        if not allowed:
            return JSONResponse(
                {"detail": "too many requests"}, status_code=429,
                headers={"Retry-After": str(retry), **security.security_headers()})

    response = await call_next(request)
    for k, v in security.security_headers().items():
        response.headers.setdefault(k, v)
    return response


def require_csrf(request: Request) -> None:
    """
    Double-submit CSRF check on state-changing requests.

    The session cookie is already SameSite=Lax, which blocks a cross-site form
    POST from carrying it. This is the second layer: a token the server writes
    to a readable cookie and requires echoed in a header. Another origin can
    neither read that cookie nor set the header, so it cannot forge the pair.
    """
    if request.method in ("GET", "HEAD", "OPTIONS"):
        return
    cookie = request.cookies.get(security.CSRF_COOKIE)
    header = request.headers.get(security.CSRF_HEADER)
    if not security.csrf_valid(cookie, header):
        raise HTTPException(403, "CSRF token missing or invalid")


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


class SignupNew(BaseModel):
    email: str
    password: str
    name: str
    pharmacy_name: str
    city: str = ""
    licence_no: str = ""


class SignupInvite(BaseModel):
    email: str
    password: str
    name: str
    invite_code: str


class InviteRequest(BaseModel):
    role: str = "pharmacist"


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

@app.post("/api/auth/login", dependencies=[Depends(require_csrf)])
def login(creds: Credentials, request: Request, response: Response):
    ip = security.client_ip(request)
    ua = request.headers.get("user-agent", "")

    # Per-account lockout, separate from the per-address rate limit. Both are
    # needed: one address spraying many accounts is caught by the limiter, a
    # botnet grinding one account is caught by the lockout.
    locked, wait = security.is_locked(creds.email)
    if locked:
        security.audit("login.blocked", creds.email, ip, ua, "account locked")
        raise HTTPException(
            429,
            f"Too many failed sign-in attempts. Try again in "
            f"{security.human_wait(wait)}. If you have forgotten the password, "
            f"run: python backend/account.py password {creds.email}",
            headers={"Retry-After": str(wait)})

    allowed, retry = security.login_limiter.check(f"login:{ip}")
    if not allowed:
        security.audit("login.blocked", creds.email, ip, ua, "rate limited")
        raise HTTPException(
            429, f"Too many sign-in attempts from this device. Try again in "
                 f"{security.human_wait(retry)}.",
            headers={"Retry-After": str(retry)})

    try:
        token = auth_mod.authenticate(creds.email, creds.password)
    except ValueError as exc:
        security.record_failure(creds.email)
        security.audit("login.failure", creds.email, ip, ua)
        # Deliberately generic about *which* half is wrong - that must never
        # leak - but specific about how many tries are left, which leaks
        # nothing and is the difference between a user who retries carefully
        # and one who clicks eight times and locks themselves out.
        left = max(0, security.LOGIN_MAX_ATTEMPTS - security.failure_count(creds.email))
        detail = "Email or password is incorrect."
        if left <= 3:
            detail += (f" {left} attempt{'s' if left != 1 else ''} left before "
                       f"this account is locked for "
                       f"{security.human_wait(security.LOCKOUT_SECONDS)}.")
        raise HTTPException(401, detail) from exc

    security.record_success(creds.email)
    security.audit("login.success", creds.email, ip, ua)
    _set_session_cookies(response, token)
    return auth_mod.principal_from_session(token).to_dict()


def _issue_csrf_cookie(response: Response) -> None:
    """
    Plant a fresh CSRF token.

    Readable by design - the page has to echo it back in a header - and it
    grants nothing on its own. Rotated whenever the session changes so a token
    never outlives the session it was issued alongside.
    """
    response.set_cookie(
        security.CSRF_COOKIE, security.issue_csrf_token(), httponly=False,
        samesite="lax", max_age=auth_mod.SESSION_DAYS * 86400, path="/",
        secure=os.getenv("COOKIE_SECURE", "").lower() == "true")


def _set_session_cookies(response: Response, token: str) -> None:
    """Session cookie (HttpOnly) plus the CSRF token the page must echo back."""
    secure = os.getenv("COOKIE_SECURE", "").lower() == "true"
    response.set_cookie(
        auth_mod.SESSION_COOKIE, token, httponly=True, samesite="lax",
        max_age=auth_mod.SESSION_DAYS * 86400, secure=secure, path="/")
    # Readable by design - the page has to send it back in a header. It carries
    # no authority on its own; it only proves the request came from our origin.
    response.set_cookie(
        security.CSRF_COOKIE, security.issue_csrf_token(), httponly=False,
        samesite="lax", max_age=auth_mod.SESSION_DAYS * 86400,
        secure=secure, path="/")


@app.post("/api/auth/logout")
def logout(request: Request, response: Response):
    p = auth_mod.resolve(request.cookies.get(auth_mod.SESSION_COOKIE), None)
    auth_mod.logout(request.cookies.get(auth_mod.SESSION_COOKIE, ""))
    response.delete_cookie(auth_mod.SESSION_COOKIE, path="/")
    _issue_csrf_cookie(response)
    security.audit("logout", p.email if p else "", security.client_ip(request),
                   request.headers.get("user-agent", ""))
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
        "google": oauth.enabled(),
        "local": True,
    }


@app.post("/api/auth/signup", dependencies=[Depends(require_csrf)])
def signup(body: SignupNew, request: Request, response: Response):
    """
    Open a new pharmacy and become its owner.

    Public by necessity - this is how the first account of a shop comes to
    exist - so it is rate limited on the same budget as sign-in, and the
    duplicate-email message is worded so the form cannot be used to test which
    addresses are already registered.
    """
    ip = security.client_ip(request)
    ua = request.headers.get("user-agent", "")
    allowed, retry = security.signup_attempt_limiter.check(f"signup:{ip}")
    if not allowed:
        security.audit("signup.blocked", body.email, ip, ua, "rate limited")
        raise HTTPException(
            429, f"Too many attempts. Try again in {security.human_wait(retry)}.",
            headers={"Retry-After": str(retry)})
    try:
        made = signup_mod.signup_new_pharmacy(
            body.email, body.password, body.name,
            body.pharmacy_name, body.city, body.licence_no)
    except ValueError as exc:
        # A rejected form is not a created account, so it does not spend the
        # creation budget - only the (generous) attempt budget above.
        security.audit("signup.rejected", body.email, ip, ua, str(exc)[:120])
        raise HTTPException(400, str(exc)) from exc

    allowed, retry = security.signup_create_limiter.check(f"created:{ip}")
    if not allowed:
        security.audit("signup.blocked", body.email, ip, ua, "creation limit")
        raise HTTPException(429, f"Too many new workspaces from here. "
                                 f"Try again in {retry // 60 + 1} minutes.",
                            headers={"Retry-After": str(retry)})

    security.audit("signup.success", body.email, ip, ua,
                   f"opened pharmacy {made['pharmacy_id']}")
    token = auth_mod.issue_session(made["user_id"])
    _set_session_cookies(response, token)
    return {**made, **auth_mod.principal_from_session(token).to_dict()}


@app.post("/api/auth/signup/invite", dependencies=[Depends(require_csrf)])
def signup_invite(body: SignupInvite, request: Request, response: Response):
    """Join an existing pharmacy using a code an owner generated."""
    ip = security.client_ip(request)
    ua = request.headers.get("user-agent", "")
    allowed, retry = security.signup_attempt_limiter.check(f"signup:{ip}")
    if not allowed:
        security.audit("signup.blocked", body.email, ip, ua, "rate limited")
        raise HTTPException(
            429, f"Too many attempts. Try again in {security.human_wait(retry)}.",
            headers={"Retry-After": str(retry)})
    try:
        made = signup_mod.signup_with_invite(
            body.email, body.password, body.name, body.invite_code)
    except ValueError as exc:
        security.audit("signup.rejected", body.email, ip, ua, str(exc)[:120])
        raise HTTPException(400, str(exc)) from exc

    security.audit("signup.success", body.email, ip, ua,
                   f"joined pharmacy {made['pharmacy_id']} as {made['role']}")
    token = auth_mod.issue_session(made["user_id"])
    _set_session_cookies(response, token)
    return {**made, **auth_mod.principal_from_session(token).to_dict()}


@app.post("/api/auth/password-check", dependencies=[Depends(require_csrf)])
def password_check(body: dict = Body(...)):
    """Strength feedback for the sign-up form. Nothing is stored or logged."""
    pw = str(body.get("password", ""))[:200]
    out = signup_mod.password_score(pw)
    out["problem"] = signup_mod.password_problem(
        pw, str(body.get("email", "")), str(body.get("name", "")))
    return out


@app.post("/api/pharmacy/{pharmacy_id}/invites", dependencies=[Depends(require_csrf)])
def create_invite(body: InviteRequest, pharmacy_id: int = Depends(require_member),
                  principal: Principal = Depends(current_principal)):
    """
    Mint a single-use invite code. Owners only.

    The plain code is in this response and nowhere else - only its SHA-256
    digest is stored, so it cannot be read back later.
    """
    if principal.role_for(pharmacy_id) != "owner":
        raise HTTPException(403, "only an owner can invite people")
    try:
        made = signup_mod.create_invite(pharmacy_id, body.role, principal.email)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    security.audit("invite.created", principal.email, "", "",
                   f"pharmacy {pharmacy_id} role {body.role}")
    return made


@app.get("/api/pharmacy/{pharmacy_id}/invites")
def list_invites(pharmacy_id: int = Depends(require_member),
                 principal: Principal = Depends(current_principal)):
    if principal.role_for(pharmacy_id) != "owner":
        raise HTTPException(403, "only an owner can see invites")
    return signup_mod.list_invites(pharmacy_id)


@app.get("/api/auth/sessions")
def my_sessions(request: Request, principal: Principal = Depends(current_principal)):
    """
    Every live session for the signed-in account.

    Shown so a person can see for themselves that a session is a real, revocable
    server-side row and not merely a cookie their browser happens to hold.
    """
    import hashlib as _h
    current = _h.sha256(
        (request.cookies.get(auth_mod.SESSION_COOKIE) or "").encode()).hexdigest()
    return [{"created_at": row["created_at"], "expires_at": row["expires_at"],
             "current": row["token_hash"] == current}
            for row in db.rows(
                "SELECT token_hash, created_at, expires_at FROM session "
                "WHERE user_id = ? ORDER BY created_at DESC",
                (str(principal.user_id),))]


@app.post("/api/auth/sessions/revoke", dependencies=[Depends(require_csrf)])
def revoke_sessions(request: Request, response: Response,
                    principal: Principal = Depends(current_principal)):
    """Sign out of every device, including this one."""
    count = auth_mod.revoke_all_sessions(principal.user_id)
    security.audit("sessions.revoked", principal.email,
                   security.client_ip(request),
                   request.headers.get("user-agent", ""), f"{count} revoked")
    response.delete_cookie(auth_mod.SESSION_COOKIE, path="/")
    _issue_csrf_cookie(response)
    return {"revoked": count}


@app.get("/api/auth/google/start")
def google_start(request: Request, next: str = "/"):
    """Begin Google sign-in. Redirects to Google's consent screen."""
    if not oauth.enabled():
        raise HTTPException(404, "Google sign-in is not configured")
    allowed, retry = security.login_limiter.check(f"oauth:{security.client_ip(request)}")
    if not allowed:
        raise HTTPException(429, f"too many attempts; try again in {retry}s")
    url = oauth.begin(next)
    security.audit("oauth.start", "", security.client_ip(request),
                   request.headers.get("user-agent", ""))
    return RedirectResponse(url, status_code=302)


@app.get("/api/auth/google/callback")
def google_callback(request: Request, response: Response,
                    code: str = "", state: str = "", error: str = ""):
    """
    Google returns here. Every check below is required, and each one blocks a
    specific attack - see oauth.py for which.
    """
    ip = security.client_ip(request)
    ua = request.headers.get("user-agent", "")
    if not oauth.enabled():
        raise HTTPException(404, "Google sign-in is not configured")

    if error:
        security.audit("oauth.denied", "", ip, ua, error[:120])
        raise HTTPException(400, "sign-in was cancelled")

    # state must exist, match a pending flow, and be consumed exactly once
    flow = oauth.take_flow(state)
    if not flow:
        security.audit("oauth.bad_state", "", ip, ua, "unknown, reused or expired state")
        raise HTTPException(400, "invalid or expired sign-in attempt")
    if not code:
        raise HTTPException(400, "no authorization code returned")

    try:
        tokens = oauth.exchange_code(code, flow["code_verifier"])
        claims = oauth.verify_id_token(tokens.get("id_token", ""), flow["nonce"])
    except (ValueError, RuntimeError) as exc:
        security.audit("oauth.failure", "", ip, ua, str(exc)[:200])
        # Generic to the caller; the detail is in the audit trail.
        raise HTTPException(401, "Google sign-in could not be verified") from exc

    user_id = oauth.link_or_create_user(claims)
    row = db.row("SELECT * FROM app_user WHERE id = ?", (user_id,))
    if row and row.get("disabled"):
        security.audit("oauth.disabled", claims.get("email", ""), ip, ua)
        raise HTTPException(403, "this account is disabled")

    token = auth_mod.issue_session(user_id)
    security.audit("oauth.success", claims.get("email", ""), ip, ua)

    # next_path came from our own allow-list when the flow was created, so this
    # cannot be turned into an open redirect.
    target = flow["next_path"] if flow["next_path"] in oauth.SAFE_NEXT else "/"
    redirect = RedirectResponse(target, status_code=302)
    _set_session_cookies(redirect, token)
    return redirect


@app.get("/api/security/audit")
def security_audit(limit: int = Query(100, ge=1, le=500),
                   principal: Principal = Depends(current_principal)):
    """Authentication event log. Owners only - it names other users."""
    if "owner" not in principal.memberships.values():
        raise HTTPException(403, "owners only")
    return security.recent_audit(limit)


@app.post("/api/auth/register", dependencies=[Depends(require_csrf)])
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

@app.get("/api/mongo/status")
def mongo_status(principal: Principal = Depends(current_principal)):
    """
    What the cloud copy holds, and whether it is keeping up.

    Requires a session: the collection counts describe a pharmacy's business.
    The cluster host is shown with credentials stripped.
    """
    return mongo.status()


@app.post("/api/mongo/sync", dependencies=[Depends(require_csrf)])
def mongo_sync(principal: Principal = Depends(current_principal)):
    """Force a full push. Owners only - it reads every table."""
    if "owner" not in principal.memberships.values():
        raise HTTPException(403, "owners only")
    if not mongo.enabled():
        raise HTTPException(400, "MongoDB is not configured")
    out = mongo.sync_all()
    security.audit("mongo.sync", principal.email, "", "",
                   f"{sum((out.get('collections') or {}).values())} documents")
    return out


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

@app.post("/api/pharmacy/{pharmacy_id}/inventory", dependencies=[Depends(require_csrf)])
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


@app.post("/api/pharmacy/{pharmacy_id}/import/preview", dependencies=[Depends(require_csrf)])
async def import_preview(file: UploadFile = File(...),
                         pharmacy_id: int = Depends(require_writer)):
    raw = await file.read()
    if len(raw) > MAX_UPLOAD_BYTES:
        raise HTTPException(413, "file is larger than 8 MB")
    try:
        parsed = csvimport.parse(raw, file.filename or "upload.csv")
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    # The preview can be large; the client only renders a sample.
    return {**parsed, "rows": parsed["rows"][:200],
            "total_rows": len(parsed["rows"]),
            "problems": parsed["problems"][:100]}


@app.post("/api/pharmacy/{pharmacy_id}/import/commit", dependencies=[Depends(require_csrf)])
async def import_commit(file: UploadFile = File(...),
                        replace: bool = Form(False),
                        principal: Principal = Depends(current_principal),
                        pharmacy_id: int = Depends(require_writer)):
    raw = await file.read()
    if len(raw) > MAX_UPLOAD_BYTES:
        raise HTTPException(413, "file is larger than 8 MB")
    try:
        parsed = csvimport.parse(raw, file.filename or "upload.csv")
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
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


@app.post("/api/pharmacy/{pharmacy_id}/ledger", dependencies=[Depends(require_csrf)])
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


@app.post("/api/sync", dependencies=[Depends(require_csrf)])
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


@app.post("/api/pharmacy/{pharmacy_id}/notify", dependencies=[Depends(require_csrf)])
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
def index(request: Request):
    page = FRONTEND / "index.html"
    body = page.read_text(encoding="utf-8") if page.exists() else "<h1>RecallReach</h1>"
    resp = HTMLResponse(body)
    # Every visitor gets a CSRF token, not only signed-in ones, because
    # registration and sign-in are themselves state-changing POSTs that have to
    # carry one. Issued only when absent so a reload does not invalidate the
    # token a page already holds.
    if not request.cookies.get(security.CSRF_COOKIE):
        resp.set_cookie(security.CSRF_COOKIE, security.issue_csrf_token(),
                        httponly=False, samesite="lax", path="/",
                        max_age=auth_mod.SESSION_DAYS * 86400,
                        secure=os.getenv("COOKIE_SECURE", "").lower() == "true")
    return resp


@app.get("/favicon.ico")
def favicon():
    """A shield in the brand colour, so the tab is identifiable."""
    svg = ('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24">'
           '<path fill="#6c5ce7" d="M12 2 4 5.5v6c0 5 3.4 9.3 8 10.5 '
           '4.6-1.2 8-5.5 8-10.5v-6z"/>'
           '<path fill="#fff" d="m10.6 15.4-3-3 1.4-1.4 1.6 1.6 4.4-4.4 1.4 1.4z"/>'
           '</svg>')
    return Response(svg, media_type="image/svg+xml",
                    headers={"Cache-Control": "public, max-age=86400"})


@app.get("/fonts/{name}")
def font_file(name: str):
    """
    Serve a self-hosted typeface.

    The fonts are bundled rather than pulled from Google because the CSP allows
    no external origin at all, the application has to work on a pharmacy counter
    with no internet, and a webfont request is a request that tells someone else
    who is using this. Name is matched against the directory, never joined
    blindly, so "../" leads nowhere.
    """
    if not name.endswith(".woff2") or "/" in name or "\\" in name or ".." in name:
        raise HTTPException(404, "not found")
    path = FRONTEND / "fonts" / name
    if not path.is_file():
        raise HTTPException(404, "not found")
    return FileResponse(path, media_type="font/woff2", headers={
        # Immutable: the filename changes when the font does.
        "Cache-Control": "public, max-age=31536000, immutable"})


@app.get("/app.js")
def appjs():
    return FileResponse(FRONTEND / "app.js", media_type="application/javascript")


@app.get("/theme.css")
def theme():
    return FileResponse(FRONTEND / "theme.css", media_type="text/css")


if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host="127.0.0.1", port=8000)
