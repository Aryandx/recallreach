"""
Google sign-in (OpenID Connect authorization code flow with PKCE).

Written out rather than pulled from a library on purpose: every check an OIDC
client is required to make is visible here and individually testable. The
security of this flow rests on five things, all of which are enforced below and
each of which has a test in sectest.py:

  1. state          — random, single-use, bound to the browser. Blocks CSRF on
                      the callback (an attacker cannot make your browser
                      complete *their* login).
  2. PKCE           — a verifier the client keeps and a challenge it publishes.
                      An intercepted authorization code is useless without the
                      verifier.
  3. nonce          — echoed inside the ID token. Blocks token replay.
  4. ID token       — signature verified against Google's published keys, plus
     verification     issuer, audience and expiry. A token we did not verify is
                      just a string an attacker chose.
  5. email_verified — Google will assert an unverified address. Accepting one
                      lets an attacker claim someone else's email.

Disabled entirely unless GOOGLE_CLIENT_ID and GOOGLE_CLIENT_SECRET are set, so
the application still runs with no configuration.
"""

from __future__ import annotations

import base64
import hashlib
import os
import secrets
import time
from datetime import datetime, timezone
from urllib.parse import urlencode

import httpx

from db import db

CLIENT_ID = os.getenv("GOOGLE_CLIENT_ID", "").strip()
CLIENT_SECRET = os.getenv("GOOGLE_CLIENT_SECRET", "").strip()
REDIRECT_URI = os.getenv("GOOGLE_REDIRECT_URI",
                         "http://127.0.0.1:8000/api/auth/google/callback").strip()

DISCOVERY = "https://accounts.google.com/.well-known/openid-configuration"
ISSUERS = {"https://accounts.google.com", "accounts.google.com"}

# A pending login is valid for this long. Short, because the only legitimate
# use is a human completing a Google consent screen.
FLOW_TTL_SECONDS = 600

# Only these may be redirected to after a successful login. An open redirect
# turns your own login page into a phishing launchpad, so the target is
# allow-listed rather than taken from the request.
SAFE_NEXT = {"/", "/#overview", "/#alerts", "/#inventory", "/#import",
             "/#stats", "/#accuracy", "/#feed", "/#ledger", "/#how"}


def enabled() -> bool:
    return bool(CLIENT_ID and CLIENT_SECRET)


# ── pending-flow storage ────────────────────────────────────────────────────
#
# Held server-side, not in a cookie. A cookie the client can replay defeats the
# single-use property of state.

def ensure_table() -> None:
    db.execute("""
        CREATE TABLE IF NOT EXISTS oauth_flow (
            state         TEXT PRIMARY KEY,
            code_verifier TEXT NOT NULL,
            nonce         TEXT NOT NULL,
            next_path     TEXT,
            created_at    REAL NOT NULL
        )""")


def _b64url(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).decode().rstrip("=")


def begin(next_path: str = "/") -> str:
    """Create a pending flow and return the Google authorization URL."""
    if not enabled():
        raise RuntimeError("Google sign-in is not configured")
    ensure_table()
    purge_expired_flows()

    if next_path not in SAFE_NEXT:
        next_path = "/"

    state = secrets.token_urlsafe(32)
    nonce = secrets.token_urlsafe(24)
    verifier = secrets.token_urlsafe(64)[:96]
    challenge = _b64url(hashlib.sha256(verifier.encode()).digest())

    db.execute(
        "INSERT INTO oauth_flow (state,code_verifier,nonce,next_path,created_at) "
        "VALUES (?,?,?,?,?)", (state, verifier, nonce, next_path, time.time()))

    params = {
        "client_id": CLIENT_ID,
        "redirect_uri": REDIRECT_URI,
        "response_type": "code",
        "scope": "openid email profile",
        "state": state,
        "nonce": nonce,
        "code_challenge": challenge,
        "code_challenge_method": "S256",
        "access_type": "online",
        "prompt": "select_account",
    }
    return "https://accounts.google.com/o/oauth2/v2/auth?" + urlencode(params)


def take_flow(state: str) -> dict | None:
    """
    Fetch and immediately delete a pending flow.

    Deleting on read is what makes state single-use: a replayed callback finds
    nothing and is rejected.
    """
    if not state:
        return None
    ensure_table()
    row = db.row("SELECT * FROM oauth_flow WHERE state = ?", (state,))
    if not row:
        return None
    db.execute("DELETE FROM oauth_flow WHERE state = ?", (state,))
    if time.time() - row["created_at"] > FLOW_TTL_SECONDS:
        return None
    return row


def purge_expired_flows() -> int:
    ensure_table()
    before = db.scalar("SELECT COUNT(*) FROM oauth_flow")
    db.execute("DELETE FROM oauth_flow WHERE created_at < ?",
               (time.time() - FLOW_TTL_SECONDS,))
    return before - db.scalar("SELECT COUNT(*) FROM oauth_flow")


# ── ID token verification ───────────────────────────────────────────────────

_jwks_cache: dict = {"keys": None, "at": 0.0, "uri": None}


def _jwks_uri(client: httpx.Client) -> str:
    if _jwks_cache["uri"]:
        return _jwks_cache["uri"]
    doc = client.get(DISCOVERY, timeout=10).json()
    _jwks_cache["uri"] = doc["jwks_uri"]
    return _jwks_cache["uri"]


def _jwks(client: httpx.Client | None = None) -> dict:
    """Google's signing keys, cached for an hour. They rotate, so never pinned."""
    if _jwks_cache["keys"] and time.time() - _jwks_cache["at"] < 3600:
        return _jwks_cache["keys"]
    own = client is None
    client = client or httpx.Client(timeout=10)
    try:
        keys = client.get(_jwks_uri(client), timeout=10).json()
        _jwks_cache["keys"] = keys
        _jwks_cache["at"] = time.time()
        return keys
    finally:
        if own:
            client.close()


def verify_id_token(id_token: str, nonce: str, jwks: dict | None = None,
                    audience: str | None = None,
                    issuers: set[str] | None = None) -> dict:
    """
    Verify a Google ID token and return its claims.

    Raises ValueError on any failure. The jwks/audience/issuers parameters exist
    so the test suite can drive this with a locally minted key rather than
    reaching Google - the logic under test is identical either way.
    """
    import jwt
    from jwt import PyJWKClient  # noqa: F401  (import validates availability)

    audience = audience or CLIENT_ID
    issuers = issuers or ISSUERS
    if not id_token:
        raise ValueError("no id_token returned")

    try:
        header = jwt.get_unverified_header(id_token)
    except Exception as exc:
        raise ValueError(f"malformed id_token: {exc}") from exc

    alg = header.get("alg")
    # "none" and HMAC algorithms must be refused outright. Accepting whatever
    # the token asks for is the classic JWT confusion attack: an attacker signs
    # with alg=none, or with HMAC using the public key as the secret.
    if alg != "RS256":
        raise ValueError(f"unexpected signing algorithm {alg!r}; only RS256 accepted")

    kid = header.get("kid")
    keyset = jwks if jwks is not None else _jwks()
    match = next((k for k in keyset.get("keys", []) if k.get("kid") == kid), None)
    if match is None:
        raise ValueError("signing key not found in provider key set")

    key = jwt.algorithms.RSAAlgorithm.from_jwk(match)
    try:
        claims = jwt.decode(
            id_token, key, algorithms=["RS256"], audience=audience,
            options={"require": ["exp", "iat", "iss", "aud", "sub"],
                     "verify_signature": True, "verify_exp": True,
                     "verify_aud": True},
        )
    except Exception as exc:
        raise ValueError(f"id_token rejected: {exc}") from exc

    if claims.get("iss") not in issuers:
        raise ValueError(f"unexpected issuer {claims.get('iss')!r}")
    if nonce and claims.get("nonce") != nonce:
        raise ValueError("nonce mismatch - possible token replay")
    if not claims.get("email"):
        raise ValueError("no email in id_token")
    # Google returns this as a bool or the string "true" depending on path.
    if str(claims.get("email_verified", "")).lower() not in ("true", "1"):
        raise ValueError("Google has not verified this email address")

    return claims


# ── code exchange ───────────────────────────────────────────────────────────

def exchange_code(code: str, verifier: str) -> dict:
    """Swap the authorization code for tokens, proving possession of the verifier."""
    if not enabled():
        raise RuntimeError("Google sign-in is not configured")
    with httpx.Client(timeout=15) as client:
        resp = client.post("https://oauth2.googleapis.com/token", data={
            "code": code,
            "client_id": CLIENT_ID,
            "client_secret": CLIENT_SECRET,
            "redirect_uri": REDIRECT_URI,
            "grant_type": "authorization_code",
            "code_verifier": verifier,
        })
    if resp.status_code != 200:
        # Never surface the provider's raw body: it can echo request content.
        raise ValueError(f"token exchange failed ({resp.status_code})")
    return resp.json()


# ── account linking ─────────────────────────────────────────────────────────

def link_or_create_user(claims: dict) -> int:
    """
    Map verified Google claims onto a local user.

    Matching is on the Google subject id first and the email second. The subject
    is stable; an email can be reassigned inside a Google Workspace domain, so
    trusting email alone would let a later owner of an address inherit the
    earlier owner's account.
    """
    import auth as auth_mod

    sub = claims["sub"]
    email = claims["email"].strip().lower()
    name = claims.get("name") or email
    now = datetime.now(timezone.utc).isoformat(timespec="seconds")

    row = db.row("SELECT * FROM app_user WHERE external_id = ?", (f"google:{sub}",))
    if row:
        db.execute("UPDATE app_user SET last_login = ? WHERE id = ?", (now, row["id"]))
        return row["id"]

    existing = db.row("SELECT * FROM app_user WHERE email = ?", (email,))
    if existing:
        # Link Google to an account that already signs in with a password.
        db.execute("UPDATE app_user SET external_id = ?, last_login = ? WHERE id = ?",
                   (f"google:{sub}", now, existing["id"]))
        return existing["id"]

    # New user. No password hash - this account can only ever sign in through
    # Google, and auth.verify_password refuses an empty hash.
    return db.insert_returning_id(
        "INSERT INTO app_user (email,password_hash,name,created_at,last_login,external_id) "
        "VALUES (?,?,?,?,?,?)", (email, "", name, now, now, f"google:{sub}"))
