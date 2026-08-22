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
    return db.insert_returning_id(
        "INSERT INTO app_user (email, password_hash, name, created_at) VALUES (?,?,?,?)",
        (email, hash_password(password), name.strip() or email, _iso(now())),
    )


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


def _memberships(user_id) -> dict[int, str]:
    return {r["pharmacy_id"]: r["role"] for r in
            db.rows("SELECT pharmacy_id, role FROM pharmacy_user WHERE user_id = ?",
                    (str(user_id),))}


def authenticate(email: str, password: str) -> str:
    """Returns a session token. Raises ValueError on bad credentials."""
    email = email.strip().lower()
    user = db.row("SELECT * FROM app_user WHERE email = ?", (email,))
    # Hash regardless of whether the user exists, so response time does not
    # reveal which email addresses are registered.
    ok = verify_password(password, user["password_hash"]) if user else \
        verify_password(password, hash_password("dummy-value-for-timing"))
    if not user or not ok:
        raise ValueError("email or password is incorrect")
    if user.get("disabled"):
        raise ValueError("this account is disabled")

    token = secrets.token_urlsafe(32)
    db.execute(
        "INSERT INTO session (token_hash, user_id, created_at, expires_at) VALUES (?,?,?,?)",
        (hashlib.sha256(token.encode()).hexdigest(), str(user["id"]),
         _iso(now()), _iso(now() + timedelta(days=SESSION_DAYS))),
    )
    db.execute("UPDATE app_user SET last_login = ? WHERE id = ?", (_iso(now()), user["id"]))
    return token


def logout(token: str) -> None:
    if token:
        db.execute("DELETE FROM session WHERE token_hash = ?",
                   (hashlib.sha256(token.encode()).hexdigest(),))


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
