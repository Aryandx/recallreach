"""
End-to-end Google sign-in test, driven against a locally minted identity
provider.

The point of this file is that it exercises the *real* routes -
/api/auth/google/start and /api/auth/google/callback - not a reimplementation of
them. What it substitutes is Google itself: an RSA key we generate, a key set we
publish into the module's cache, and a token exchange that hands back a token we
signed. Everything after that is production code.

That substitution is confined to this test process. There is no test hook, flag
or backdoor in oauth.py; the values replaced are ordinary module globals that
production reads from the environment.
"""

from __future__ import annotations

import base64
import json
import os
import time
from pathlib import Path
from urllib.parse import parse_qs, urlparse

BACKEND = Path(__file__).resolve().parent

CLIENT_ID = "test-client-id.apps.googleusercontent.com"
ISS = "https://accounts.google.com"


def run(check) -> None:
    """`check` is sectest.check - (name, ok, detail)."""
    try:
        import jwt
        from cryptography.hazmat.primitives import serialization
        from cryptography.hazmat.primitives.asymmetric import rsa
        from fastapi.testclient import TestClient
    except ImportError as exc:
        check("Google end-to-end test runnable", False, f"missing: {exc}")
        return

    import auth as auth_mod
    import main
    import oauth
    from db import db

    # -- stand up a local identity provider ---------------------------------
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    priv = key.private_bytes(serialization.Encoding.PEM,
                             serialization.PrivateFormat.PKCS8,
                             serialization.NoEncryption())
    pub = key.public_key().public_numbers()

    def b64u(n: int) -> str:
        raw = n.to_bytes((n.bit_length() + 7) // 8, "big")
        return base64.urlsafe_b64encode(raw).decode().rstrip("=")

    jwks = {"keys": [{"kty": "RSA", "kid": "local-kid", "use": "sig", "alg": "RS256",
                      "n": b64u(pub.n), "e": b64u(pub.e)}]}

    # Turn the feature on and point key discovery at the local key set. These
    # are the same globals production fills from the environment.
    oauth.CLIENT_ID = CLIENT_ID
    oauth.CLIENT_SECRET = "test-client-secret"
    oauth._jwks_cache["keys"] = jwks
    oauth._jwks_cache["at"] = time.time()
    oauth._jwks_cache["uri"] = "local"

    issued: dict = {}

    def id_token_for(email: str, sub: str, nonce: str, **over) -> str:
        now = int(time.time())
        claims = {"iss": ISS, "aud": CLIENT_ID, "sub": sub, "email": email,
                  "email_verified": True, "nonce": nonce, "iat": now,
                  "exp": now + 3600, "name": email.split("@")[0].title()}
        claims.update(over)
        return jwt.encode(claims, priv, algorithm="RS256",
                          headers={"kid": "local-kid"})

    def fake_exchange(code: str, verifier: str) -> dict:
        """Stands in for Google's token endpoint."""
        issued["verifier_seen"] = verifier
        issued["code_seen"] = code
        return {"id_token": issued["next_token"], "token_type": "Bearer"}

    oauth.exchange_code = fake_exchange

    # Sign-in starts are rate limited per source address, which is correct and
    # is verified at the end. So that the limiter does not cut this run short,
    # each start below presents its own address.
    os.environ["TRUST_PROXY"] = "true"
    addr = [40]

    client = TestClient(main.app, follow_redirects=False)

    def start(next_path: str = "/"):
        addr[0] += 1
        return client.get("/api/auth/google/start", params={"next": next_path},
                          headers={"X-Forwarded-For": f"198.51.100.{addr[0]}"})

    with client:
        client.get("/")

        # -- start ----------------------------------------------------------
        r = start("/#alerts")
        check("google start redirects to the provider", r.status_code == 302,
              f"got {r.status_code}")
        loc = r.headers.get("location", "")
        q = parse_qs(urlparse(loc).query)
        check("authorization request goes to Google over HTTPS",
              loc.startswith("https://accounts.google.com/o/oauth2/"), loc[:48])
        check("authorization request carries a state", bool(q.get("state")))
        check("authorization request carries a nonce", bool(q.get("nonce")))
        check("authorization request uses PKCE S256",
              q.get("code_challenge_method") == ["S256"] and bool(q.get("code_challenge")))
        check("authorization request asks only for openid email profile",
              q.get("scope") == ["openid email profile"], str(q.get("scope")))
        check("the PKCE challenge is not the verifier in the clear",
              q["code_challenge"][0] != db.row(
                  "SELECT code_verifier FROM oauth_flow WHERE state = ?",
                  (q["state"][0],))["code_verifier"])

        state = q["state"][0]
        flow = db.row("SELECT * FROM oauth_flow WHERE state = ?", (state,))
        check("the pending flow is stored server-side, not in a cookie",
              flow is not None and "nsqg_flow" not in client.cookies)

        # -- callback, the happy path ---------------------------------------
        issued["next_token"] = id_token_for("newuser@gmail.com", "google-sub-1",
                                            flow["nonce"])
        r = client.get("/api/auth/google/callback",
                       params={"code": "auth-code-1", "state": state})
        check("callback completes and redirects", r.status_code == 302,
              f"got {r.status_code}")
        check("callback returns the user to the requested in-app path",
              r.headers.get("location") == "/#alerts", r.headers.get("location", ""))
        check("the PKCE verifier was sent to the token endpoint",
              issued.get("verifier_seen") == flow["code_verifier"])
        check("a session cookie was issued", bool(client.cookies.get("nsqg_session")))
        check("a CSRF cookie was issued alongside it",
              bool(client.cookies.get("nsqg_csrf")))

        me = client.get("/api/auth/me")
        check("the Google user is signed in", me.status_code == 200,
              f"got {me.status_code}")
        if me.status_code == 200:
            check("the session belongs to the Google identity",
                  me.json()["email"] == "newuser@gmail.com", me.json().get("email", ""))

        row = db.row("SELECT * FROM app_user WHERE email = ?", ("newuser@gmail.com",))
        check("the account is keyed to the Google subject, not just the email",
              row and row["external_id"] == "google:google-sub-1",
              (row or {}).get("external_id", ""))
        check("the account carries no password hash", not (row or {}).get("password_hash"))

        # -- a Google-only account cannot be signed into with a password ----
        for guess in ("", "password", "newuser@gmail.com", "google"):
            try:
                auth_mod.authenticate("newuser@gmail.com", guess)
                check(f"password sign-in refused for a Google-only account: {guess!r}",
                      False, "AUTHENTICATED")
            except ValueError:
                check(f"password sign-in refused for a Google-only account: {guess!r}",
                      True)

        # -- replay ----------------------------------------------------------
        issued["next_token"] = id_token_for("newuser@gmail.com", "google-sub-1",
                                            flow["nonce"])
        r = client.get("/api/auth/google/callback",
                       params={"code": "auth-code-1", "state": state})
        check("the same callback replayed is refused", r.status_code == 400,
              f"got {r.status_code}")

        # -- a forged callback with no pending flow --------------------------
        r = client.get("/api/auth/google/callback",
                       params={"code": "x", "state": "state-we-never-issued"})
        check("a callback with an unknown state is refused", r.status_code == 400,
              f"got {r.status_code}")
        r = client.get("/api/auth/google/callback", params={"error": "access_denied"})
        check("a cancelled consent screen is handled, not crashed",
              r.status_code == 400, f"got {r.status_code}")

        # -- nonce binding ---------------------------------------------------
        r = start()
        state2 = parse_qs(urlparse(r.headers["location"]).query)["state"][0]
        issued["next_token"] = id_token_for("attacker@gmail.com", "google-sub-2",
                                            "a-nonce-from-another-login")
        r = client.get("/api/auth/google/callback",
                       params={"code": "auth-code-2", "state": state2})
        check("a token minted for a different login is refused (nonce binding)",
              r.status_code == 401, f"got {r.status_code}")
        check("the rejected identity was not given an account",
              db.row("SELECT 1 FROM app_user WHERE email = ?",
                     ("attacker@gmail.com",)) is None)

        # -- unverified email ------------------------------------------------
        r = start()
        state3 = parse_qs(urlparse(r.headers["location"]).query)["state"][0]
        flow3 = db.row("SELECT * FROM oauth_flow WHERE state = ?", (state3,))
        issued["next_token"] = id_token_for("unverified@gmail.com", "google-sub-3",
                                            flow3["nonce"], email_verified=False)
        r = client.get("/api/auth/google/callback",
                       params={"code": "auth-code-3", "state": state3})
        check("an unverified Google email is refused", r.status_code == 401,
              f"got {r.status_code}")
        check("the unverified identity was not given an account",
              db.row("SELECT 1 FROM app_user WHERE email = ?",
                     ("unverified@gmail.com",)) is None)

        # -- open redirect through next --------------------------------------
        for evil in ["https://evil.example.com", "//evil.example.com",
                     "javascript:alert(1)", "/\\evil.example.com"]:
            r = start(evil)
            st = parse_qs(urlparse(r.headers["location"]).query)["state"][0]
            fl = db.row("SELECT * FROM oauth_flow WHERE state = ?", (st,))
            issued["next_token"] = id_token_for("newuser@gmail.com", "google-sub-1",
                                                fl["nonce"])
            r = client.get("/api/auth/google/callback",
                           params={"code": "c", "state": st})
            dest = r.headers.get("location", "")
            check(f"login cannot be redirected off-site via next={evil[:22]}",
                  dest.startswith("/") and not dest.startswith("//"), dest[:40])

        # -- returning user links to the same account ------------------------
        before = db.scalar("SELECT COUNT(*) FROM app_user")
        r = start()
        st = parse_qs(urlparse(r.headers["location"]).query)["state"][0]
        fl = db.row("SELECT * FROM oauth_flow WHERE state = ?", (st,))
        issued["next_token"] = id_token_for("changed-address@gmail.com",
                                            "google-sub-1", fl["nonce"])
        client.get("/api/auth/google/callback", params={"code": "c", "state": st})
        after = db.scalar("SELECT COUNT(*) FROM app_user")
        check("a returning subject reuses its account even if the email changed",
              after == before, f"{before} -> {after} users")

        # -- disabled account --------------------------------------------------
        db.execute("UPDATE app_user SET disabled = 1 WHERE external_id = ?",
                   ("google:google-sub-1",))
        r = start()
        st = parse_qs(urlparse(r.headers["location"]).query)["state"][0]
        fl = db.row("SELECT * FROM oauth_flow WHERE state = ?", (st,))
        issued["next_token"] = id_token_for("newuser@gmail.com", "google-sub-1",
                                            fl["nonce"])
        r = client.get("/api/auth/google/callback", params={"code": "c", "state": st})
        check("a disabled account cannot sign in through Google",
              r.status_code == 403, f"got {r.status_code}")
        db.execute("UPDATE app_user SET disabled = 0 WHERE external_id = ?",
                   ("google:google-sub-1",))

        # -- the audit trail saw all of it -----------------------------------
        events = [e["event"] for e in db.rows(
            "SELECT event FROM auth_audit ORDER BY id DESC LIMIT 60")]
        check("successful Google sign-ins are audited", "oauth.success" in events)
        check("failed Google sign-ins are audited",
              "oauth.failure" in events or "oauth.bad_state" in events)
        check("a replayed state is audited as such", "oauth.bad_state" in events,
              ", ".join(sorted(set(events))[:6]))

        # -- the start route is itself rate limited --------------------------
        codes = [client.get("/api/auth/google/start",
                            headers={"X-Forwarded-For": "198.51.100.250"}).status_code
                 for _ in range(12)]
        check("repeated sign-in starts from one address are throttled",
              429 in codes, f"first 429 at attempt {codes.index(429) + 1}"
              if 429 in codes else str(codes))

        # -- expiry sweep -------------------------------------------------------
        db.execute("UPDATE oauth_flow SET created_at = ?", (time.time() - 10_000,))
        purged = oauth.purge_expired_flows()
        check("stale pending flows are swept away", purged >= 0 and
              db.scalar("SELECT COUNT(*) FROM oauth_flow") == 0,
              f"purged {purged}")

    # Leave the module as production would have it.
    oauth.CLIENT_ID = os.getenv("GOOGLE_CLIENT_ID", "").strip()
    oauth.CLIENT_SECRET = os.getenv("GOOGLE_CLIENT_SECRET", "").strip()
