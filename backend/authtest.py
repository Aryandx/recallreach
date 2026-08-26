"""
End-to-end test of the account lifecycle.

Runs the real routes against a throwaway database: open a pharmacy, sign out,
sign back in, invite a colleague, have them join, and confirm the two shops
cannot see each other. It also tries the ways this should fail - weak passwords,
reused invite codes, duplicate emails, someone else's pharmacy.

Run:  python backend/authtest.py
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

BACKEND = Path(__file__).resolve().parent
sys.path.insert(0, str(BACKEND))

PASS: list[str] = []
FAIL: list[str] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    (PASS if ok else FAIL).append(name)
    print(f"  {'PASS' if ok else 'FAIL'}  {name}" + (f"   [{detail}]" if detail else ""),
          flush=True)


def main() -> int:
    data = BACKEND.parent / ".authtest"
    data.mkdir(exist_ok=True)
    for f in data.iterdir():
        try:
            f.unlink()
        except OSError:
            pass
    os.environ["RECALLREACH_DATA"] = str(data)
    os.environ["RECALLREACH_NO_SCHEDULER"] = "1"
    os.environ["TRUST_PROXY"] = "true"
    # This suite creates real accounts. They belong in the throwaway database,
    # never in the user's MongoDB cluster.
    os.environ["MONGODB_URI"] = ""

    from fastapi.testclient import TestClient
    import main as app_main
    from db import db

    def client(ip: str) -> TestClient:
        c = TestClient(app_main.app, follow_redirects=False,
                       headers={"X-Forwarded-For": ip})
        c.get("/")
        return c

    def tok(c: TestClient) -> dict:
        return {"X-CSRF-Token": c.cookies.get("nsqg_csrf") or ""}

    with TestClient(app_main.app):
        pass                      # run the lifespan once so migrations apply

    print("\n[1] opening a new pharmacy")
    anita = client("198.51.100.11")
    r = anita.post("/api/auth/signup", headers=tok(anita), json={
        "email": "anita@sunrisemedicals.in", "password": "sunrise-counter-2026",
        "name": "Anita Deshmukh", "pharmacy_name": "Sunrise Medicals",
        "city": "Nashik, Maharashtra", "licence_no": "MH-RTL-21A-004417"})
    check("sign-up succeeds", r.status_code == 200, f"got {r.status_code}: {r.text[:90]}")
    made = r.json() if r.status_code == 200 else {}
    check("the new account owns the new pharmacy", made.get("role") == "owner")
    check("a session is issued immediately", bool(anita.cookies.get("nsqg_session")))
    check("the account is signed in", anita.get("/api/auth/me").status_code == 200)
    pid_a = made.get("pharmacy_id")

    row = db.row("SELECT * FROM app_user WHERE email = ?", ("anita@sunrisemedicals.in",))
    check("the account is in the local database", row is not None)
    check("the password is stored as a scrypt hash, never in the clear",
          bool(row) and row["password_hash"].startswith("scrypt$")
          and "sunrise-counter-2026" not in row["password_hash"])
    check("the pharmacy row was created",
          (db.row("SELECT name FROM pharmacy WHERE id = ?", (pid_a,)) or {})
          .get("name") == "Sunrise Medicals")
    check("membership links the two",
          db.row("SELECT role FROM pharmacy_user WHERE user_id = ? AND pharmacy_id = ?",
                 (str(row["id"]), pid_a))["role"] == "owner")

    print("\n[2] passwords that must be refused")
    for pw, why in [("short1", "too short"),
                    ("password123", "in every breach list"),
                    ("aaaaaaaaaaaa", "too few distinct characters"),
                    ("ravi@shopmed.in-x", "contains the email")]:
        c = client("198.51.100.12")
        r = c.post("/api/auth/signup", headers=tok(c), json={
            "email": "ravi@shopmed.in", "password": pw, "name": "Ravi Kumar",
            "pharmacy_name": "Shop Med"})
        check(f"refused ({why})", r.status_code == 400, f"got {r.status_code}")

    print("\n[3] duplicate email")
    c = client("198.51.100.13")
    r = c.post("/api/auth/signup", headers=tok(c), json={
        "email": "anita@sunrisemedicals.in", "password": "another-good-password",
        "name": "Impostor", "pharmacy_name": "Fake Pharmacy"})
    check("a second account on the same email is refused", r.status_code == 400,
          f"got {r.status_code}")
    check("the refusal does not confirm the address is registered",
          "already" not in r.text.lower() or "cannot be used" in r.text.lower(),
          r.json().get("detail", "")[:60])
    check("no orphan pharmacy was left behind",
          db.row("SELECT id FROM pharmacy WHERE name = ?", ("Fake Pharmacy",)) is None)

    print("\n[4] signing out and back in")
    anita.post("/api/auth/logout", headers=tok(anita))
    check("signed out", anita.get("/api/auth/me").status_code == 401)
    anita = client("198.51.100.11")
    r = anita.post("/api/auth/login", headers=tok(anita), json={
        "email": "anita@sunrisemedicals.in", "password": "sunrise-counter-2026"})
    check("signs back in with the chosen password", r.status_code == 200,
          f"got {r.status_code}")
    bad = client("198.51.100.14")
    r = bad.post("/api/auth/login", headers=tok(bad),
                 json={"email": "anita@sunrisemedicals.in", "password": "wrong-one"})
    check("the wrong password does not work", r.status_code == 401, f"got {r.status_code}")
    detail = r.json().get("detail", "")
    check("the refusal names neither half",
          "incorrect" in detail.lower() and not any(
              w in detail.lower() for w in
              ("no such", "not registered", "unknown email", "wrong password")),
          detail[:70])
    r = bad.post("/api/auth/login", headers={"X-CSRF-Token": "forged"},
                 json={"email": "anita@sunrisemedicals.in", "password": "wrong-one"})
    check("a sign-in without a matching CSRF token never reaches the password check",
          r.status_code == 403, f"got {r.status_code}")

    print("\n[5] inviting a colleague")
    r = anita.post(f"/api/pharmacy/{pid_a}/invites", headers=tok(anita),
                   json={"role": "pharmacist"})
    check("an owner can mint an invite", r.status_code == 200, f"got {r.status_code}")
    code = r.json().get("code", "")
    check("the code is human-readable and grouped", len(code) == 14 and code.count("-") == 2,
          code)
    check("only a hash of the code is stored",
          db.row("SELECT 1 FROM invite WHERE code_hash = ?", (code,)) is None
          and db.scalar("SELECT COUNT(*) FROM invite") == 1)
    listed = anita.get(f"/api/pharmacy/{pid_a}/invites").json()
    check("the invite list never returns a usable code",
          all("code" not in row for row in listed))
    check("the invite shows as open", listed[0]["status"] == "open")

    print("\n[6] the colleague joins")
    vikram = client("198.51.100.15")
    r = vikram.post("/api/auth/signup/invite", headers=tok(vikram), json={
        "email": "vikram@sunrisemedicals.in", "password": "counter-two-evening",
        "name": "Vikram Rao", "invite_code": code})
    check("joining with the code works", r.status_code == 200,
          f"got {r.status_code}: {r.text[:90]}")
    joined = r.json() if r.status_code == 200 else {}
    check("they land in the inviting pharmacy", joined.get("pharmacy_id") == pid_a)
    check("with the role the invite carried", joined.get("role") == "pharmacist")
    check("and are signed in straight away",
          vikram.get("/api/auth/me").status_code == 200)

    print("\n[7] the code cannot be used twice")
    third = client("198.51.100.16")
    r = third.post("/api/auth/signup/invite", headers=tok(third), json={
        "email": "someone@else.in", "password": "yet-another-password",
        "name": "Someone Else", "invite_code": code})
    check("a used code is refused", r.status_code == 400, f"got {r.status_code}")
    check("the refused sign-up created no account",
          db.row("SELECT 1 FROM app_user WHERE email = ?", ("someone@else.in",)) is None)
    r = third.post("/api/auth/signup/invite", headers=tok(third), json={
        "email": "someone@else.in", "password": "yet-another-password",
        "name": "Someone Else", "invite_code": "ZZZZ-ZZZZ-ZZZZ"})
    check("an invented code is refused", r.status_code == 400, f"got {r.status_code}")

    print("\n[8] role limits")
    check("a pharmacist cannot mint invites",
          vikram.post(f"/api/pharmacy/{pid_a}/invites", headers=tok(vikram),
                      json={"role": "owner"}).status_code == 403)
    check("a pharmacist cannot list invites",
          vikram.get(f"/api/pharmacy/{pid_a}/invites").status_code == 403)

    print("\n[9] two pharmacies cannot see each other")
    bhavna = client("198.51.100.17")
    r = bhavna.post("/api/auth/signup", headers=tok(bhavna), json={
        "email": "bhavna@cityhealth.in", "password": "cityhealth-front-desk",
        "name": "Bhavna Shah", "pharmacy_name": "City Health Chemist",
        "city": "Pune, Maharashtra"})
    pid_b = r.json().get("pharmacy_id")
    check("a second pharmacy opens independently", pid_b and pid_b != pid_a,
          f"{pid_a} vs {pid_b}")
    for suffix in ("inventory", "alerts", "ledger", "stats", "invites"):
        check(f"the second owner cannot read the first's {suffix}",
              bhavna.get(f"/api/pharmacy/{pid_a}/{suffix}").status_code in (403, 404))
    check("nor write to it",
          bhavna.post(f"/api/pharmacy/{pid_a}/inventory", headers=tok(bhavna),
                      json={"product_name": "x", "batch_no": "y", "quantity": 1}
                      ).status_code in (403, 404))
    check("each owner sees only their own pharmacy",
          [m["pharmacy_id"] for m in bhavna.get("/api/auth/me").json()["memberships"]]
          == [pid_b])

    print("\n[10] sessions are visible and revocable")
    rows = anita.get("/api/auth/sessions").json()
    check("the account can list its own sessions", isinstance(rows, list) and rows)
    check("exactly one is marked as this device",
          sum(1 for r in rows if r["current"]) == 1)
    check("the session list leaks no token",
          all("token" not in k for row in rows for k in row))
    before = db.scalar("SELECT COUNT(*) FROM session WHERE user_id = ?",
                       (str(row_id(db, "anita@sunrisemedicals.in")),))
    anita.post("/api/auth/sessions/revoke", headers=tok(anita))
    after = db.scalar("SELECT COUNT(*) FROM session WHERE user_id = ?",
                      (str(row_id(db, "anita@sunrisemedicals.in")),))
    check("revoking clears every session for that account", before > 0 and after == 0,
          f"{before} -> {after}")
    check("the revoked session no longer works",
          anita.get("/api/auth/me").status_code == 401)
    check("the colleague's session is untouched",
          vikram.get("/api/auth/me").status_code == 200)

    print("\n[11] the audit trail recorded it")
    events = [e["event"] for e in db.rows("SELECT event FROM auth_audit")]
    for want in ("signup.success", "signup.rejected", "login.success",
                 "login.failure", "invite.created", "sessions.revoked", "logout"):
        check(f"audited: {want}", want in events)
    blob = str(db.rows("SELECT * FROM auth_audit"))
    check("no password appears in the audit trail", "sunrise-counter-2026" not in blob)
    check("no invite code appears in the audit trail", code not in blob)

    print(f"\n{len(PASS)} passed, {len(FAIL)} failed")
    if FAIL:
        print("FAILED: " + "; ".join(FAIL))
    return 1 if FAIL else 0


def row_id(db, email: str):
    return db.row("SELECT id FROM app_user WHERE email = ?", (email,))["id"]


if __name__ == "__main__":
    sys.exit(main())
