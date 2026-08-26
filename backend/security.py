"""
Security controls: response headers, rate limiting, brute-force lockout,
CSRF, and an authentication audit trail.

Scope note, stated honestly. This is a single-process application that a
pharmacy runs on one machine. The controls below are the ones that actually
apply to that shape. Rate-limit and lockout state is held in memory, which is
correct for one process and wrong for several behind a load balancer - the
limiter would then permit N times the intended rate. That is documented rather
than hidden, and SECURITY.md says what to swap in (Redis) before scaling out.

Nothing here is a substitute for the tenant checks in main.py. These are the
outer layers; authorisation is still enforced per request against the session.
"""

from __future__ import annotations

import hmac
import os
import secrets
import time
from collections import defaultdict, deque
from datetime import datetime, timezone

from db import db

# ── configuration ───────────────────────────────────────────────────────────
HTTPS_ONLY = os.getenv("COOKIE_SECURE", "").lower() == "true"

LOGIN_MAX_ATTEMPTS = int(os.getenv("LOGIN_MAX_ATTEMPTS", "8"))
LOGIN_WINDOW_SECONDS = int(os.getenv("LOGIN_WINDOW_SECONDS", "300"))
LOCKOUT_SECONDS = int(os.getenv("LOCKOUT_SECONDS", "900"))

# Generous, because a legitimate operator clicking around a dashboard makes a
# lot of requests. The point is to stop scripted abuse, not to police humans.
API_MAX_REQUESTS = int(os.getenv("API_MAX_REQUESTS", "300"))
API_WINDOW_SECONDS = int(os.getenv("API_WINDOW_SECONDS", "60"))

CSRF_COOKIE = "nsqg_csrf"
CSRF_HEADER = "x-csrf-token"


# ── response headers ────────────────────────────────────────────────────────

def _inline_script_hashes() -> list[str]:
    """
    CSP hashes for the inline scripts the page actually ships.

    The theme is applied by a tiny inline script in <head> so the correct
    colours are set before first paint - moving it to an external file would
    reintroduce the flash it exists to prevent. So it stays inline and is
    allow-listed by hash, which is strictly narrower than 'unsafe-inline':
    only these exact bytes may run, and editing the script without updating
    the policy would break it loudly rather than quietly widening it.

    Computed from the file at import, so it cannot drift.
    """
    import base64
    import hashlib
    import re
    from pathlib import Path

    page = Path(__file__).resolve().parent.parent / "frontend" / "index.html"
    if not page.exists():
        return []
    html = page.read_text(encoding="utf-8")
    out = []
    for m in re.finditer(r"<script(?![^>]*\bsrc=)[^>]*>(.*?)</script>", html, re.S):
        digest = hashlib.sha256(m.group(1).encode("utf-8")).digest()
        out.append("'sha256-" + base64.b64encode(digest).decode() + "'")
    return out


_INLINE_HASHES = " ".join(_inline_script_hashes())


def security_headers(https: bool = HTTPS_ONLY) -> dict[str, str]:
    """
    Headers applied to every response.

    The CSP allows inline styles because the interface sets a handful of
    element styles directly; it does NOT allow inline script, which is the
    direction that actually matters for XSS. There is no external origin in the
    policy at all - no CDN, no font host, no analytics - so a successful
    injection has nowhere to send anything.
    """
    csp = (
        "default-src 'self'; "
        f"script-src 'self'{(' ' + _INLINE_HASHES) if _INLINE_HASHES else ''}; "
        # Hashes, never 'unsafe-inline' - see _inline_script_hashes().
        "style-src 'self' 'unsafe-inline'; "
        "img-src 'self' data:; "
        "font-src 'self'; "
        "connect-src 'self'; "                   # blocks exfiltration to other hosts
        "form-action 'self'; "
        "frame-ancestors 'none'; "               # clickjacking
        "base-uri 'none'; "                      # blocks <base> tag hijacking
        "object-src 'none'"
    )
    headers = {
        "Content-Security-Policy": csp,
        "X-Content-Type-Options": "nosniff",
        "X-Frame-Options": "DENY",
        "Referrer-Policy": "no-referrer",
        "Permissions-Policy": "geolocation=(), microphone=(), camera=(), payment=()",
        "Cross-Origin-Opener-Policy": "same-origin",
        "Cross-Origin-Resource-Policy": "same-origin",
        # Do not let a proxy or browser cache an authenticated API response.
        "Cache-Control": "no-store",
    }
    if https:
        headers["Strict-Transport-Security"] = "max-age=31536000; includeSubDomains"
    return headers


# ── sliding-window rate limiting ────────────────────────────────────────────

class SlidingWindow:
    """
    Fixed number of events per rolling window, keyed by caller.

    A deque of timestamps per key. Old entries are discarded on read, so memory
    is bounded by active callers rather than by total traffic.
    """

    def __init__(self, limit: int, window: int):
        self.limit = limit
        self.window = window
        self._hits: dict[str, deque] = defaultdict(deque)

    def check(self, key: str) -> tuple[bool, int]:
        """Returns (allowed, seconds_until_retry)."""
        now = time.time()
        q = self._hits[key]
        cutoff = now - self.window
        while q and q[0] < cutoff:
            q.popleft()
        if len(q) >= self.limit:
            return False, int(q[0] + self.window - now) + 1
        q.append(now)
        return True, 0

    def reset(self, key: str) -> None:
        self._hits.pop(key, None)

    def sweep(self) -> int:
        """Drop keys with no recent activity. Called from the scheduler."""
        cutoff = time.time() - self.window
        dead = [k for k, q in self._hits.items() if not q or q[-1] < cutoff]
        for k in dead:
            self._hits.pop(k, None)
        return len(dead)


api_limiter = SlidingWindow(API_MAX_REQUESTS, API_WINDOW_SECONDS)
login_limiter = SlidingWindow(LOGIN_MAX_ATTEMPTS, LOGIN_WINDOW_SECONDS)

# Sign-up needs two limits, because it is guarding against two different
# things and one number cannot do both:
#
#   signup_attempt_limiter  a person filling in a form gets it wrong - a short
#                           password, a mistyped email - and tries again. That
#                           is normal, so the budget is generous. Its job is
#                           only to stop a script hammering the endpoint.
#   signup_create_limiter   actually creating accounts is the expensive,
#                           abusable action, so it is metered separately and
#                           tightly. A real pharmacy opens one workspace, not
#                           five an hour.
#
# The first version used the 8-per-5-minutes login budget for both, which meant
# four typos locked a genuine user out of registering for five minutes.
signup_attempt_limiter = SlidingWindow(
    int(os.getenv("SIGNUP_MAX_ATTEMPTS", "40")),
    int(os.getenv("SIGNUP_WINDOW_SECONDS", "300")))
signup_create_limiter = SlidingWindow(
    int(os.getenv("SIGNUP_MAX_CREATED", "5")),
    int(os.getenv("SIGNUP_CREATE_WINDOW_SECONDS", "3600")))


# ── brute-force lockout ─────────────────────────────────────────────────────
#
# Rate limiting is per source address; lockout is per account. Both are needed:
# an attacker spraying one password across many accounts from one address is
# caught by the limiter, and an attacker with a botnet grinding one account is
# caught by the lockout.

# Held in the database, not in memory. Two reasons, and the second is the one
# that matters: a restart used to wipe every lockout, so the control evaporated
# exactly when someone was poking at the process; and an operator locked out of
# their own shop had no way to clear it without editing code. Now
# `python backend/account.py unlock <email>` works, and a lockout survives.


def ensure_lockout_table() -> None:
    db.execute("""
        CREATE TABLE IF NOT EXISTS login_lockout (
            identifier   TEXT PRIMARY KEY,
            failures     INTEGER NOT NULL DEFAULT 0,
            locked_until REAL    NOT NULL DEFAULT 0,
            updated_at   TEXT
        )""")


def _lockout_row(key: str) -> dict:
    try:
        row = db.row("SELECT * FROM login_lockout WHERE identifier = ?", (key,))
    except Exception:
        ensure_lockout_table()
        row = None
    return row or {"identifier": key, "failures": 0, "locked_until": 0.0}


def human_wait(seconds: int) -> str:
    """"900s" tells a pharmacist nothing. "15 minutes" tells them to have tea."""
    seconds = max(0, int(seconds))
    if seconds < 60:
        return f"{seconds} seconds"
    minutes = (seconds + 59) // 60
    if minutes < 60:
        return f"{minutes} minute" + ("s" if minutes != 1 else "")
    hours = minutes / 60
    return f"{hours:.1f} hours"


def locked_until(identifier: str) -> float:
    return float(_lockout_row(identifier.strip().lower())["locked_until"] or 0)


def is_locked(identifier: str) -> tuple[bool, int]:
    until = locked_until(identifier)
    if until > time.time():
        return True, int(until - time.time()) + 1
    return False, 0


def record_failure(identifier: str) -> None:
    key = identifier.strip().lower()
    row = _lockout_row(key)
    failures = int(row["failures"] or 0) + 1
    until = 0.0
    if failures >= LOGIN_MAX_ATTEMPTS:
        until = time.time() + LOCKOUT_SECONDS
        failures = 0
        audit("login.lockout", identifier=key,
              detail=f"locked for {LOCKOUT_SECONDS}s")
    _write_lockout(key, failures, until)


def _write_lockout(key: str, failures: int, until: float) -> None:
    from datetime import datetime, timezone
    now = datetime.now(timezone.utc).isoformat(timespec="seconds")
    try:
        if db.row("SELECT 1 FROM login_lockout WHERE identifier = ?", (key,)):
            db.execute("UPDATE login_lockout SET failures = ?, locked_until = ?, "
                       "updated_at = ? WHERE identifier = ?",
                       (failures, until, now, key))
        else:
            db.execute("INSERT INTO login_lockout (identifier, failures, "
                       "locked_until, updated_at) VALUES (?,?,?,?)",
                       (key, failures, until, now))
    except Exception:
        ensure_lockout_table()


def record_success(identifier: str) -> None:
    clear_lockout(identifier)


def clear_lockout(identifier: str) -> None:
    """Reset failures and any lock. Used on success, and by account.py."""
    try:
        db.execute("DELETE FROM login_lockout WHERE identifier = ?",
                   (identifier.strip().lower(),))
    except Exception:
        ensure_lockout_table()


def failure_count(identifier: str) -> int:
    return int(_lockout_row(identifier.strip().lower())["failures"] or 0)


# ── CSRF, double-submit ─────────────────────────────────────────────────────
#
# The session cookie is SameSite=Lax, which already stops a cross-site form
# POST from carrying it. This is the second layer: a token the server sets in a
# readable cookie and requires echoed back in a header. An attacker on another
# origin cannot read the cookie, so cannot produce the header.

def issue_csrf_token() -> str:
    return secrets.token_urlsafe(32)


def csrf_valid(cookie_token: str | None, header_token: str | None) -> bool:
    if not cookie_token or not header_token:
        return False
    return hmac.compare_digest(cookie_token, header_token)


# ── authentication audit trail ──────────────────────────────────────────────

_audit_broken = False


def ensure_audit_table() -> None:
    db.execute("""
        CREATE TABLE IF NOT EXISTS auth_audit (
            id         INTEGER PRIMARY KEY,
            at         TEXT NOT NULL,
            event      TEXT NOT NULL,
            identifier TEXT,
            source_ip  TEXT,
            user_agent TEXT,
            detail     TEXT
        )""")


def audit(event: str, identifier: str = "", source_ip: str = "",
          user_agent: str = "", detail: str = "") -> None:
    """
    Record an authentication-relevant event.

    Deliberately never records a password, a token, or a token prefix. If this
    table leaks it must not help anyone get in. Identifiers are recorded because
    an audit trail that cannot say *who* is not worth keeping.
    """
    try:
        db.execute(
            "INSERT INTO auth_audit (at,event,identifier,source_ip,user_agent,detail) "
            "VALUES (?,?,?,?,?,?)",
            (datetime.now(timezone.utc).isoformat(timespec="seconds"), event,
             (identifier or "")[:160], (source_ip or "")[:64],
             (user_agent or "")[:200], (detail or "")[:300]),
        )
    except Exception as exc:
        # An audit failure must never block a login. It must also never be
        # invisible: the first version of this swallowed the error, and a
        # missing table meant every authentication event was discarded without
        # a word. Warn once, then stay quiet so a persistent fault cannot flood
        # the console.
        global _audit_broken
        if not _audit_broken:
            _audit_broken = True
            print(f"  WARNING: audit trail is not recording ({exc}). "
                  f"Authentication events are being lost.", flush=True)
        return

    # Same line to MongoDB, so the log is readable off this machine.
    try:
        import mongo
        if mongo.enabled():
            mongo.mirror_audit({
                "at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                "event": event, "identifier": (identifier or "")[:160],
                "source_ip": (source_ip or "")[:64],
                "user_agent": (user_agent or "")[:200],
                "detail": (detail or "")[:300]})
    except Exception:
        pass


def recent_audit(limit: int = 100) -> list[dict]:
    return db.rows("SELECT * FROM auth_audit ORDER BY id DESC LIMIT ?", (limit,))


# ── request helpers ─────────────────────────────────────────────────────────

def client_ip(request) -> str:
    """
    The caller's address.

    X-Forwarded-For is only trusted when TRUST_PROXY is set, because otherwise
    any client can spoof it and walk straight past the rate limiter by sending a
    fresh value on every request.
    """
    if os.getenv("TRUST_PROXY", "").lower() == "true":
        fwd = request.headers.get("x-forwarded-for", "")
        if fwd:
            return fwd.split(",")[0].strip()[:64]
    return (request.client.host if request.client else "unknown")[:64]
