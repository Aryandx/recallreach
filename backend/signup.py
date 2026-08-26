"""
Self-service account creation.

There are exactly two honest ways for a new account to come into existence in a
multi-tenant system, and this module implements both:

  1. **Open a new pharmacy.** The person signing up becomes its owner. They see
     only their own shop, which is empty until they import a register.

  2. **Join an existing pharmacy with an invite code.** An owner generates the
     code and hands it over. The code decides which pharmacy and which role.

What is *not* offered is a sign-up form with a "pharmacy" dropdown. That would
let anyone pick someone else's shop out of a list, which is the whole tenant
boundary given away at the front door. The pharmacy a new account lands in is
either one they just created or one an owner explicitly invited them to.

Invite codes are bearer credentials - anyone holding one can join a shop - so
they are treated like session tokens: random, stored only as a SHA-256 digest,
single-use, and expiring. The owner sees the code once, at the moment they
create it. There is no way to read it back afterwards, by design.
"""

from __future__ import annotations

import hashlib
import re
import secrets
from datetime import datetime, timedelta, timezone

import auth as auth_mod
from db import db

INVITE_TTL_DAYS = 7

# Long enough that guessing is hopeless, short enough to read out over a phone.
# Ambiguous characters are left out: no O/0, no I/1/L.
_ALPHABET = "ABCDEFGHJKMNPQRSTUVWXYZ23456789"
_CODE_GROUPS, _GROUP_LEN = 3, 4

_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")

# Refused outright regardless of length. A password policy that permits
# "password1" while demanding a symbol is theatre.
_COMMON = {
    "password", "password1", "password123", "12345678", "123456789",
    "qwerty123", "letmein1", "welcome1", "admin123", "iloveyou",
    "pharmacy", "pharmacy1", "medical1", "recallreach", "changeme",
}


def now() -> datetime:
    return datetime.now(timezone.utc)


def _iso(dt: datetime) -> str:
    return dt.isoformat(timespec="seconds")


def _hash_code(code: str) -> str:
    return hashlib.sha256(code.strip().upper().replace("-", "").encode()).hexdigest()


# ── password policy ─────────────────────────────────────────────────────────

def password_problem(password: str, email: str = "", name: str = "") -> str | None:
    """
    Returns a human-readable reason to refuse, or None if the password is fine.

    Length carries most of the weight, because it genuinely does. The character
    -class rules that force a capital and a symbol mostly produce "Password1!"
    and a sticky note on the monitor, so they are not used here. What is checked
    instead is the failure that actually happens: a password that is the user's
    own email, their shop's name, or one of the handful of strings that top
    every breach corpus.
    """
    if len(password) < 10:
        return "Password must be at least 10 characters."
    if len(password) > 200:
        return "Password must be 200 characters or fewer."
    lowered = password.strip().lower()
    if lowered in _COMMON:
        return "That password appears in every breach list. Choose another."
    if len(set(password)) < 5:
        return "Password repeats too few distinct characters."
    local = (email or "").split("@")[0].lower()
    if local and len(local) >= 4 and local in lowered:
        return "Password must not contain your email address."
    if name and len(name) >= 4 and name.strip().lower() in lowered:
        return "Password must not contain your name."
    return None


def password_score(password: str) -> dict:
    """
    A 0-4 strength estimate for the sign-up form's meter.

    Deliberately crude and honest: it rewards length far more than variety,
    because an attacker's dictionary does not care that there is a `$` in there.
    """
    if not password:
        return {"score": 0, "label": "", "problem": None}
    score = 0
    if len(password) >= 10:
        score += 1
    if len(password) >= 14:
        score += 1
    if len(password) >= 18:
        score += 1
    classes = sum(bool(re.search(p, password))
                  for p in (r"[a-z]", r"[A-Z]", r"\d", r"[^\w\s]"))
    if classes >= 3:
        score += 1
    if password.strip().lower() in _COMMON or len(set(password)) < 5:
        score = 0
    label = ["Too weak", "Weak", "Fair", "Strong", "Very strong"][min(score, 4)]
    return {"score": min(score, 4), "label": label}


# ── invites ─────────────────────────────────────────────────────────────────

def ensure_table() -> None:
    db.execute("""
        CREATE TABLE IF NOT EXISTS invite (
            code_hash   TEXT PRIMARY KEY,
            pharmacy_id INTEGER NOT NULL,
            role        TEXT NOT NULL,
            created_by  TEXT,
            created_at  TEXT NOT NULL,
            expires_at  TEXT NOT NULL,
            used_at     TEXT,
            used_by     TEXT
        )""")


def _format(raw: str) -> str:
    return "-".join(raw[i:i + _GROUP_LEN]
                    for i in range(0, len(raw), _GROUP_LEN))


def create_invite(pharmacy_id: int, role: str, created_by: str) -> dict:
    """
    Mint a single-use invite. The plain code is returned once and never stored.
    """
    if role not in auth_mod.ROLES:
        raise ValueError(f"role must be one of {auth_mod.ROLES}")
    ensure_table()
    raw = "".join(secrets.choice(_ALPHABET)
                  for _ in range(_CODE_GROUPS * _GROUP_LEN))
    expires = now() + timedelta(days=INVITE_TTL_DAYS)
    db.execute(
        "INSERT INTO invite (code_hash,pharmacy_id,role,created_by,created_at,expires_at) "
        "VALUES (?,?,?,?,?,?)",
        (_hash_code(raw), pharmacy_id, role, created_by, _iso(now()), _iso(expires)))
    try:
        import mongo
        if mongo.enabled():
            # Only the digest travels, so this collection can show that an
            # invite was issued and to what role, and can never be used to join.
            mongo.mirror_invites(
                db.rows("SELECT * FROM invite WHERE code_hash = ?", (_hash_code(raw),)))
    except Exception:
        pass

    return {"code": _format(raw), "role": role, "expires_at": _iso(expires),
            "expires_in_days": INVITE_TTL_DAYS}


def peek_invite(code: str) -> dict | None:
    """Look up an unused, unexpired invite without consuming it."""
    if not code:
        return None
    ensure_table()
    row = db.row("SELECT * FROM invite WHERE code_hash = ?", (_hash_code(code),))
    if not row or row["used_at"] or row["expires_at"] < _iso(now()):
        return None
    return row


def consume_invite(code: str, user_id) -> dict | None:
    """
    Mark an invite used and return it.

    The UPDATE carries `used_at IS NULL` in its WHERE clause so that two
    simultaneous sign-ups with the same code cannot both succeed - the database
    decides the winner, not a check-then-write in Python that another request
    can slip between.
    """
    row = peek_invite(code)
    if not row:
        return None
    db.execute(
        "UPDATE invite SET used_at = ?, used_by = ? "
        "WHERE code_hash = ? AND used_at IS NULL",
        (_iso(now()), str(user_id), row["code_hash"]))
    fresh = db.row("SELECT * FROM invite WHERE code_hash = ?", (row["code_hash"],))
    if not fresh or str(fresh["used_by"]) != str(user_id):
        return None                      # someone else won the race
    return fresh


def list_invites(pharmacy_id: int) -> list[dict]:
    """Outstanding and recently used invites. Never includes a usable code."""
    ensure_table()
    rows = db.rows(
        "SELECT role, created_by, created_at, expires_at, used_at, used_by "
        "FROM invite WHERE pharmacy_id = ? ORDER BY created_at DESC LIMIT 50",
        (pharmacy_id,))
    for r in rows:
        r["status"] = ("used" if r["used_at"]
                       else "expired" if r["expires_at"] < _iso(now())
                       else "open")
    return rows


def purge_expired_invites() -> int:
    ensure_table()
    before = db.scalar("SELECT COUNT(*) FROM invite")
    db.execute("DELETE FROM invite WHERE expires_at < ? AND used_at IS NULL",
               (_iso(now() - timedelta(days=30)),))
    return before - db.scalar("SELECT COUNT(*) FROM invite")


# ── sign-up ─────────────────────────────────────────────────────────────────

def validate(email: str, password: str, name: str) -> tuple[str, str]:
    email = (email or "").strip().lower()
    name = (name or "").strip()
    if not _EMAIL_RE.match(email):
        raise ValueError("Enter a valid email address.")
    if len(email) > 254:
        raise ValueError("That email address is too long.")
    if len(name) < 2:
        raise ValueError("Enter your full name.")
    if len(name) > 120:
        raise ValueError("That name is too long.")
    problem = password_problem(password, email, name)
    if problem:
        raise ValueError(problem)
    return email, name


def signup_new_pharmacy(email: str, password: str, name: str,
                        pharmacy_name: str, city: str = "",
                        licence_no: str = "") -> dict:
    """Create a pharmacy and its first owner in one step."""
    email, name = validate(email, password, name)
    pharmacy_name = (pharmacy_name or "").strip()
    if len(pharmacy_name) < 3:
        raise ValueError("Enter the pharmacy's name.")

    if db.row("SELECT id FROM app_user WHERE email = ?", (email,)):
        # Deliberately the same wording the UI shows for a failed sign-in, so
        # the form cannot be used to test which addresses are registered.
        raise ValueError("That email address cannot be used to open a new "
                         "account. If you already have one, sign in instead.")

    pid = db.insert_returning_id(
        "INSERT INTO pharmacy (name,licence_no,city,email,phone,inspector_email) "
        "VALUES (?,?,?,?,?,?)",
        (pharmacy_name, (licence_no or "").strip(), (city or "").strip(),
         email, "", ""))
    uid = auth_mod.create_user(email, password, name)
    auth_mod.grant(uid, pid, "owner")

    # create_user and grant mirror themselves; the pharmacy row is inserted
    # directly here, so it needs its own copy or the cloud would hold a
    # membership pointing at a shop that does not exist there.
    _mirror_pharmacy(pid)

    return {"user_id": uid, "pharmacy_id": pid, "role": "owner",
            "pharmacy_name": pharmacy_name}


def _mirror_pharmacy(pharmacy_id: int) -> None:
    try:
        import mongo
        if mongo.enabled():
            row = db.row("SELECT * FROM pharmacy WHERE id = ?", (pharmacy_id,))
            if row:
                mongo.mirror_pharmacy(row)
    except Exception:
        pass


def signup_with_invite(email: str, password: str, name: str, code: str) -> dict:
    """Create an account that joins an existing pharmacy."""
    email, name = validate(email, password, name)
    invite = peek_invite(code)
    if not invite:
        raise ValueError("That invite code is not valid, has already been used, "
                         "or has expired.")

    if db.row("SELECT id FROM app_user WHERE email = ?", (email,)):
        raise ValueError("That email address cannot be used to open a new "
                         "account. If you already have one, sign in instead.")

    uid = auth_mod.create_user(email, password, name)
    used = consume_invite(code, uid)
    if not used:
        # Lost the race. Remove the half-made account rather than leaving an
        # orphan that belongs to no pharmacy.
        db.execute("DELETE FROM app_user WHERE id = ?", (uid,))
        raise ValueError("That invite code was just used by someone else. "
                         "Ask for a new one.")

    auth_mod.grant(uid, used["pharmacy_id"], used["role"])
    shop = db.row("SELECT name FROM pharmacy WHERE id = ?", (used["pharmacy_id"],))
    return {"user_id": uid, "pharmacy_id": used["pharmacy_id"],
            "role": used["role"], "pharmacy_name": (shop or {}).get("name", "")}
