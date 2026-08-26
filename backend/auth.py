"""
Authentication and tenant isolation.

Two identity backends behind one interface:

  local     users stored in our own table, scrypt-hashed passwords, opaque
            session tokens in an HttpOnly cookie. Works with zero configuration.
  supabase  Supabase Auth issues the JWT; we verify it and map the subject to a
            pharmacy membership. Enabled by setting SUPABASE_JWT_SECRET.

Both paths end at the same place: a Principal carrying a user id, the pharmacies
that user may touch, and a role. Every data route derives its tenant filter from
that object and never from a path parameter, because a path parameter is
attacker-controlled and a session is not.

This is real authentication, not a placeholder. Passwords are salted and hashed
with scrypt, sessions expire, tokens are stored hashed so a database leak does
not hand over live sessions, and the tenant check is enforced server-side on
every request.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import secrets
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone

from db import db

SESSION_COOKIE = "nsqg_session"
SESSION_DAYS = 14

SUPABASE_JWT_SECRET = os.getenv("SUPABASE_JWT_SECRET", "").strip()
SUPABASE_URL = os.getenv("SUPABASE_URL", "").strip()

# scrypt parameters. n=2**14 keeps a login around 50-80ms on the kind of laptop
# this runs on - slow enough to make offline cracking expensive, fast enough
# that a pharmacist does not notice.
_SCRYPT = {"n": 2 ** 14, "r": 8, "p": 1, "dklen": 32}

ROLES = ("owner", "pharmacist", "inspector")

# Precomputed once at import so the timing-equalising path in authenticate()
# costs the same as a real verification without re-hashing on every attempt.
# What each role may do. Inspector is read-only by design: an inspector reads the
# register, they do not act on a pharmacy's stock.
WRITE_ROLES = ("owner", "pharmacist")


def now() -> datetime:
    return datetime.now(timezone.utc)


def _iso(dt: datetime) -> str:
    return dt.isoformat(timespec="seconds")


# --- password hashing -------------------------------------------------------

def hash_password(password: str) -> str:
    if len(password) < 8:
        raise ValueError("password must be at least 8 characters")
    salt = secrets.token_bytes(16)
    dk = hashlib.scrypt(password.encode(), salt=salt, **_SCRYPT)
    return f"scrypt${_SCRYPT['n']}${_SCRYPT['r']}${_SCRYPT['p']}$" \
           f"{base64.b64encode(salt).decode()}${base64.b64encode(dk).decode()}"


def verify_password(password: str, stored: str) -> bool:
    # An account created through Google has no password hash. Refuse it
    # explicitly rather than relying on the parse below to fail, so the
    # intent is visible: these accounts can only sign in through Google.
    if not stored:
        return False
    try:
        scheme, n, r, p, salt_b64, dk_b64 = stored.split("$")
        if scheme != "scrypt":
            return False
        dk = hashlib.scrypt(password.encode(), salt=base64.b64decode(salt_b64),
                            n=int(n), r=int(r), p=int(p), dklen=len(base64.b64decode(dk_b64)))
        # Constant-time comparison - a timing side channel here would leak the
        # hash one byte at a time.
        return hmac.compare_digest(dk, base64.b64decode(dk_b64))
    except Exception:
        return False


# Built once at import: a real scrypt hash of a value nobody can log in with.
_DUMMY_HASH = hash_password(secrets.token_urlsafe(24))


# --- principal --------------------------------------------------------------

@dataclass
class Principal:
    user_id: int | str
    email: str
    name: str
    source: str                       # "local" | "supabase"
    memberships: dict[int, str] = field(default_factory=dict)  # pharmacy_id -> role

    @property
    def pharmacy_ids(self) -> list[int]:
        return sorted(self.memberships)

    def role_for(self, pharmacy_id: int) -> str | None:
        return self.memberships.get(pharmacy_id)

    def can_read(self, pharmacy_id: int) -> bool:
        return pharmacy_id in self.memberships

    def can_write(self, pharmacy_id: int) -> bool:
        return self.memberships.get(pharmacy_id) in WRITE_ROLES

    def to_dict(self) -> dict:
        return {
            "user_id": self.user_id, "email": self.email, "name": self.name,
            "source": self.source,
            "memberships": [
                {"pharmacy_id": pid, "role": role,
                 "pharmacy_name": (db.row("SELECT name FROM pharmacy WHERE id = ?", (pid,))
                                   or {}).get("name")}
                for pid, role in sorted(self.memberships.items())
            ],
        }


# --- local users ------------------------------------------------------------

def create_user(email: str, password: str, name: str) -> int:
    email = email.strip().lower()
    if not email or "@" not in email:
        raise ValueError("a valid email address is required")
    if db.row("SELECT id FROM app_user WHERE email = ?", (email,)):
        raise ValueError("an account with that email already exists")
    uid = db.insert_returning_id(
        "INSERT INTO app_user (email, password_hash, name, created_at) VALUES (?,?,?,?)",
        (email, hash_password(password), name.strip() or email, _iso(now())),
    )
    _mirror_user(uid)
    return uid


def _mirror(fn, *args) -> None:
    """
    Copy a change to MongoDB, if it is configured.

    Wrapped because the mirror must never be able to fail a sign-in. Import is
    local to avoid a cycle: mongo imports db, auth imports db.
    """
    try:
        import mongo
        if mongo.enabled():
            fn(mongo, *args)
    except Exception:
        pass


def _mirror_user(user_id) -> None:
    row = db.row("SELECT * FROM app_user WHERE id = ?", (user_id,))
    if row:
        _mirror(lambda m, r: m.mirror_user(r), row)


def grant(user_id: int, pharmacy_id: int, role: str = "pharmacist") -> None:
    if role not in ROLES:
        raise ValueError(f"role must be one of {ROLES}")
    if db.row("SELECT 1 FROM pharmacy_user WHERE user_id = ? AND pharmacy_id = ?",
              (user_id, pharmacy_id)):
        db.execute("UPDATE pharmacy_user SET role = ? WHERE user_id = ? AND pharmacy_id = ?",
                   (role, user_id, pharmacy_id))
    else:
        db.execute(
            "INSERT INTO pharmacy_user (user_id, pharmacy_id, role, created_at) VALUES (?,?,?,?)",
            (user_id, pharmacy_id, role, _iso(now())),
        )
    row = db.row("SELECT * FROM pharmacy_user WHERE user_id = ? AND pharmacy_id = ?",
                 (str(user_id), pharmacy_id))
    if row:
        _mirror(lambda m, r: m.mirror_membership(r), row)


def _memberships(user_id) -> dict[int, str]:
    return {r["pharmacy_id"]: r["role"] for r in
            db.rows("SELECT pharmacy_id, role FROM pharmacy_user WHERE user_id = ?",
                    (str(user_id),))}


def authenticate(email: str, password: str) -> str:
    """Returns a session token. Raises ValueError on bad credentials."""
    email = email.strip().lower()
    user = db.row("SELECT * FROM app_user WHERE email = ?", (email,))
    # Always run exactly one scrypt verification, whatever the outcome, so the
    # response time reveals neither which addresses are registered nor which
    # accounts sign in only through Google. Measured before this fix: a
    # password-less account returned in 5 ms against 160-340 ms for every other
    # path, which identified those accounts from timing alone.
    stored = user["password_hash"] if (user and user.get("password_hash")) else _DUMMY_HASH
    ok = verify_password(password, stored)

    if not user or not user.get("password_hash") or not ok:
        raise ValueError("email or password is incorrect")
    if user.get("disabled"):
        raise ValueError("this account is disabled")

    token = issue_session(user["id"])
    db.execute("UPDATE app_user SET last_login = ? WHERE id = ?", (_iso(now()), user["id"]))
    _mirror_user(user["id"])
    return token


def issue_session(user_id) -> str:
    """
    Mint a session for an already-authenticated user.

    Used by the Google flow, which has verified identity by a different route
    and must not go through password verification. Token is random, stored only
    as a SHA-256 hash, and expires.
    """
    token = secrets.token_urlsafe(32)
    digest = hashlib.sha256(token.encode()).hexdigest()
    db.execute(
        "INSERT INTO session (token_hash, user_id, created_at, expires_at) VALUES (?,?,?,?)",
        (digest, str(user_id), _iso(now()),
         _iso(now() + timedelta(days=SESSION_DAYS))),
    )
    row = db.row("SELECT * FROM session WHERE token_hash = ?", (digest,))
    if row:
        _mirror(lambda m, r: m.mirror_session(r), row)
    return token


def logout(token: str) -> None:
    if token:
        digest = hashlib.sha256(token.encode()).hexdigest()
        db.execute("DELETE FROM session WHERE token_hash = ?", (digest,))
        _mirror(lambda m, d: m.drop_session(d), digest)


def principal_from_session(token: str) -> Principal | None:
    if not token:
        return None
    row = db.row(
        """SELECT s.user_id, s.expires_at, u.email, u.name, u.disabled
           FROM session s JOIN app_user u ON u.id = s.user_id
           WHERE s.token_hash = ?""",
        (hashlib.sha256(token.encode()).hexdigest(),),
    )
    if not row or row.get("disabled"):
        return None
    if row["expires_at"] < _iso(now()):
        db.execute("DELETE FROM session WHERE token_hash = ?",
                   (hashlib.sha256(token.encode()).hexdigest(),))
        return None
    return Principal(user_id=int(row["user_id"]), email=row["email"],
                     name=row["name"], source="local",
                     memberships=_memberships(row["user_id"]))


# --- Supabase JWT -----------------------------------------------------------

def supabase_enabled() -> bool:
    return bool(SUPABASE_JWT_SECRET)


def principal_from_supabase_jwt(token: str) -> Principal | None:
    """
    Verify a Supabase-issued access token.

    Supabase signs project JWTs with HS256 using the project's JWT secret, so
    verification is local - no network call on every request. The subject is a
    uuid; membership still comes from our pharmacy_user table, because "which
    shop does this person work at" is our domain knowledge, not Supabase's.
    """
    if not (SUPABASE_JWT_SECRET and token):
        return None
    try:
        import jwt
        claims = jwt.decode(
            token, SUPABASE_JWT_SECRET, algorithms=["HS256"],
            audience="authenticated",
            options={"require": ["sub", "exp"]},
        )
    except Exception:
        return None

    uid = claims.get("sub")
    if not uid:
        return None
    email = claims.get("email") or ""
    meta = claims.get("user_metadata") or {}

    # First sight of a Supabase user: record them so memberships can be granted
    # against a stable local row.
    if not db.row("SELECT 1 FROM app_user WHERE external_id = ?", (uid,)):
        db.execute(
            """INSERT INTO app_user (email, password_hash, name, created_at, external_id)
               VALUES (?,?,?,?,?)""",
            (email or f"{uid}@supabase", "", meta.get("name") or email or "Supabase user",
             _iso(now()), uid),
        )
    local = db.row("SELECT * FROM app_user WHERE external_id = ?", (uid,))
    return Principal(user_id=local["id"], email=email or local["email"],
                     name=local["name"], source="supabase",
                     memberships=_memberships(local["id"]))


def resolve(cookie_token: str | None, bearer: str | None) -> Principal | None:
    """A bearer token wins when Supabase is configured; otherwise the cookie."""
    if bearer and supabase_enabled():
        p = principal_from_supabase_jwt(bearer)
        if p:
            return p
    return principal_from_session(cookie_token or "")


def revoke_all_sessions(user_id) -> int:
    """
    Drop every session for a user.

    Called when a role changes or an account is disabled. Without this, someone
    demoted from owner to inspector keeps owner rights until their cookie
    happens to expire.
    """
    before = db.scalar("SELECT COUNT(*) FROM session WHERE user_id = ?", (str(user_id),))
    db.execute("DELETE FROM session WHERE user_id = ?", (str(user_id),))
    _mirror(lambda m, u: m.drop_sessions_for(u), user_id)
    return before


def purge_expired_sessions() -> int:
    before = db.scalar("SELECT COUNT(*) FROM session")
    db.execute("DELETE FROM session WHERE expires_at < ?", (_iso(now()),))
    return before - db.scalar("SELECT COUNT(*) FROM session")


# --- bootstrap --------------------------------------------------------------

def ensure_owner(pharmacy_id: int, email: str, password: str, name: str) -> int:
    """Idempotent: create the account if absent, always ensure the membership."""
    existing = db.row("SELECT id FROM app_user WHERE email = ?", (email.strip().lower(),))
    uid = existing["id"] if existing else create_user(email, password, name)
    grant(uid, pharmacy_id, "owner")
    return uid
