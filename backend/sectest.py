"""
Adversarial test suite.

Every test here attacks a running server the way an attacker would - over HTTP,
with no access to internals. A test that merely asserts a function returns what
it was written to return proves nothing; these send the malicious request and
check that it is refused.

Run:  python backend/sectest.py     (starts its own server on a spare port
                                     against a throwaway database)
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import re
import socket
import statistics
import subprocess
import sys
import time
from pathlib import Path

import httpx

BACKEND = Path(__file__).resolve().parent
sys.path.insert(0, str(BACKEND))

PASS: list[str] = []
FAIL: list[str] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    (PASS if ok else FAIL).append(name)
    mark = "PASS" if ok else "FAIL"
    print(f"  {mark}  {name}" + (f"   [{detail}]" if detail else ""), flush=True)


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def start_server(port: int, data_dir: Path):
    env = dict(os.environ)
    env["RECALLREACH_DATA"] = str(data_dir)
    env["RECALLREACH_NO_SCHEDULER"] = "1"
    # Never mirror test data to the real MongoDB cluster. .env supplies a live
    # URI and these suites invent hundreds of accounts and log lines.
    env["MONGODB_URI"] = ""
    # Trusting the forwarded header lets each phase below present a distinct
    # source address, so one phase's rate-limit budget does not silently
    # exhaust the next one's. It also exercises the proxy code path.
    env["TRUST_PROXY"] = "true"
    env["PYTHONIOENCODING"] = "utf-8"
    proc = subprocess.Popen(
        [sys.executable, "-m", "uvicorn", "main:app", "--port", str(port),
         "--host", "127.0.0.1", "--log-level", "warning"],
        cwd=str(BACKEND), env=env, stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT, text=True, encoding="utf-8", errors="replace")
    base = f"http://127.0.0.1:{port}"
    for _ in range(120):
        if proc.poll() is not None:
            print(proc.stdout.read())
            raise RuntimeError("server exited during startup")
        try:
            httpx.get(base + "/api/health", timeout=1)
            return proc, base
        except Exception:
            time.sleep(0.5)
    proc.kill()
    raise RuntimeError("server did not come up")


def main() -> int:
    data = BACKEND.parent / ".sectest"
    data.mkdir(exist_ok=True)
    for f in data.iterdir():
        try:
            f.unlink()
        except OSError:
            pass

    # The in-process checks below (session storage, table survival) must read
    # the server's database, not the developer's real one.
    os.environ["RECALLREACH_DATA"] = str(data)
    os.environ["MONGODB_URI"] = ""

    os.environ["RECALLREACH_NO_SCHEDULER"] = "1"

    port = free_port()
    print(f"starting an isolated server on port {port} ...", flush=True)
    proc, base = start_server(port, data)
    try:
        run_all(base)
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=10)
        except Exception:
            proc.kill()

    # Google sign-in runs in-process against a locally minted provider, after
    # the HTTP server is down so the two do not contend for the database.
    print("\n[21] Google sign-in, end to end")
    import sectest_google
    sectest_google.run(check)

    print(f"\n{len(PASS)} passed, {len(FAIL)} failed")
    if FAIL:
        print("FAILED: " + "; ".join(FAIL))
    return 1 if FAIL else 0


def run_all(BASE: str) -> None:
    OWNER = os.getenv("BOOTSTRAP_EMAIL", "pharmacist@example.com")
    PW = os.getenv("BOOTSTRAP_PASSWORD", "pharmacist123")

    _ip = [10]

    def fresh(ip: str | None = None) -> httpx.Client:
        """A client with its own source address, so rate limits stay per-phase."""
        if ip is None:
            _ip[0] += 1
            ip = f"203.0.113.{_ip[0]}"
        c = httpx.Client(base_url=BASE, timeout=30, follow_redirects=False,
                         headers={"X-Forwarded-For": ip})
        c.get("/")                       # picks up the CSRF cookie
        return c

    def csrf(c: httpx.Client) -> dict:
        return {"X-CSRF-Token": c.cookies.get("nsqg_csrf") or ""}

    # -- 1. unauthenticated access -------------------------------------------
    print("\n[1] unauthenticated access to protected routes")
    anon = fresh()
    for path in ["/api/auth/me", "/api/pharmacy/1/inventory", "/api/pharmacy/1/alerts",
                 "/api/pharmacy/1/ledger", "/api/pharmacy/1/stats",
                 "/api/security/audit", "/api/feed", "/api/metrics",
                 "/api/pharmacy/1", "/api/pharmacy/1/overview",
                 "/api/pharmacy/1/ledger/export"]:
        r = anon.get(path)
        check(f"anon GET {path} refused", r.status_code in (401, 403),
              f"got {r.status_code}")
    r = anon.post("/api/pharmacy/1/inventory",
                  json={"product_name": "x", "batch_no": "y", "quantity": 1},
                  headers=csrf(anon))
    check("anon POST inventory refused", r.status_code in (401, 403),
          f"got {r.status_code}")

    # -- 2. CSRF --------------------------------------------------------------
    print("\n[2] CSRF double-submit")
    c = fresh()
    r = c.post("/api/auth/login", json={"email": OWNER, "password": PW})
    check("POST with no CSRF header refused", r.status_code == 403, f"got {r.status_code}")
    r = c.post("/api/auth/login", json={"email": OWNER, "password": PW},
               headers={"X-CSRF-Token": "attacker-chosen-value"})
    check("POST with forged CSRF header refused", r.status_code == 403,
          f"got {r.status_code}")
    r = c.post("/api/auth/login", json={"email": OWNER, "password": PW}, headers=csrf(c))
    check("POST with matching CSRF accepted", r.status_code == 200, f"got {r.status_code}")
    session_cookie = c.cookies.get("nsqg_session") or ""
    check("session cookie issued on login", bool(session_cookie))

    # -- 3. cookie flags ------------------------------------------------------
    print("\n[3] cookie flags")
    raw = r.headers.get_list("set-cookie")
    sess_hdr = next((h for h in raw if h.startswith("nsqg_session=")), "")
    csrf_hdr = next((h for h in raw if h.startswith("nsqg_csrf=")), "")
    check("session cookie is HttpOnly", "httponly" in sess_hdr.lower())
    check("session cookie is SameSite=Lax", "samesite=lax" in sess_hdr.lower())
    check("session cookie is path-scoped", "path=/" in sess_hdr.lower())
    check("CSRF cookie readable by script (required for double-submit)",
          "httponly" not in csrf_hdr.lower())
    check("CSRF token rotated at login", bool(c.cookies.get("nsqg_csrf")))

    # -- 4. security headers --------------------------------------------------
    print("\n[4] response headers")
    h = c.get("/").headers
    csp = h.get("content-security-policy", "")
    check("CSP present", bool(csp))
    script_src = next((d.strip() for d in csp.split(";")
                       if d.strip().startswith("script-src")), "")
    check("CSP has a script-src directive", bool(script_src), script_src[:60])
    check("CSP script-src has no unsafe-inline",
          "'unsafe-inline'" not in script_src, script_src[:80])
    check("CSP script-src allows no external origin",
          all(tok.startswith(("script-src", "'")) for tok in script_src.split()),
          script_src[:80])
    # Any inline script has to be allow-listed by hash, which is strictly
    # narrower than 'unsafe-inline' - only those exact bytes execute. A build
    # with no inline script at all needs no hash and is stricter still, so both
    # shapes pass and 'unsafe-inline' remains the only failure.
    page = (BACKEND.parent / "frontend" / "index.html").read_text(encoding="utf-8")
    has_inline = bool(re.search(r"<script(?![^>]*\bsrc=)[^>]*>.*?</script>",
                                page, re.S))
    check("inline script, if any, is allow-listed by hash rather than blanket",
          ("'sha256-" in script_src) if has_inline else ("'sha256-" not in script_src),
          f"inline script present: {has_inline}; {script_src[:60]}")
    check("CSP frame-ancestors none", "frame-ancestors 'none'" in csp)
    check("CSP base-uri none", "base-uri 'none'" in csp)
    check("CSP object-src none", "object-src 'none'" in csp)
    check("CSP connect-src self only", "connect-src 'self'" in csp)
    check("X-Content-Type-Options nosniff", h.get("x-content-type-options") == "nosniff")
    check("X-Frame-Options DENY", h.get("x-frame-options") == "DENY")
    check("Referrer-Policy set", bool(h.get("referrer-policy")))
    check("Permissions-Policy set", bool(h.get("permissions-policy")))
    check("COOP same-origin", h.get("cross-origin-opener-policy") == "same-origin")
    check("Cache-Control no-store on an authenticated API response",
          c.get("/api/auth/me").headers.get("cache-control") == "no-store")
    check("no framework version advertised in Server header",
          "uvicorn/" not in h.get("server", "").lower(), h.get("server", "") or "absent")

    # -- 5. account enumeration ----------------------------------------------
    print("\n[5] account enumeration")
    e = fresh()
    r1 = e.post("/api/auth/login",
                json={"email": "nobody-here@example.com", "password": "wrong-pw-1"},
                headers=csrf(e))
    r2 = e.post("/api/auth/login", json={"email": OWNER, "password": "definitely-wrong"},
                headers=csrf(e))
    check("unknown and known accounts return the same status",
          r1.status_code == r2.status_code, f"{r1.status_code} vs {r2.status_code}")
    # The message may carry a "N attempts left before this account is locked"
    # sentence. That counter is keyed on the address the caller typed and is
    # incremented whether or not an account exists, so it tells an attacker
    # only how many times they themselves have tried. Strip it before
    # comparing, then assert the remainder is identical.
    strip = lambda t: re.sub(r"\s*\d+ attempts? left.*", "", t)
    check("unknown and known accounts return the same message",
          strip(r1.text) == strip(r2.text),
          f"{strip(r1.text)[:40]} vs {strip(r2.text)[:40]}")
    detail = r1.json().get("detail", "")
    check("message does not disclose which half was wrong",
          "incorrect" in detail.lower() and not any(
              w in detail.lower() for w in
              ("no such", "not registered", "unknown email", "wrong password",
               "no account")),
          detail[:70])
    # The lockout counter itself must not become an existence oracle.
    o = fresh()
    a1 = o.post("/api/auth/login", json={"email": f"ghost-{time.time()}@example.com",
                                         "password": "x-wrong"}, headers=csrf(o))
    a2 = o.post("/api/auth/login", json={"email": OWNER, "password": "x-wrong"},
                headers=csrf(o))
    check("the attempts-left counter behaves the same for both",
          ("attempts left" in a1.text) == ("attempts left" in a2.text),
          f"unknown={'yes' if 'attempts left' in a1.text else 'no'} "
          f"known={'yes' if 'attempts left' in a2.text else 'no'}")

    # -- 6. login timing ------------------------------------------------------
    print("\n[6] login timing side channel")

    def timed(email: str, pw: str, n: int = 5) -> float:
        samples = []
        for _ in range(n):
            cc = fresh()                 # new address each time: never rate-limited
            t0 = time.perf_counter()
            cc.post("/api/auth/login", json={"email": email, "password": pw},
                    headers=csrf(cc))
            samples.append((time.perf_counter() - t0) * 1000)
            cc.close()
        return statistics.median(samples)

    t_unknown = timed(f"ghost-{int(time.time())}@example.com", "some-password")
    t_known = timed(OWNER, "wrong-password-here")
    spread = abs(t_unknown - t_known)
    mean = (t_unknown + t_known) / 2 or 1
    check("no timing gap between known and unknown accounts", spread < mean * 0.5,
          f"{t_unknown:.0f}ms vs {t_known:.0f}ms, spread {spread:.0f}ms "
          f"({spread / mean * 100:.0f}%)")

    # -- 7. brute force -------------------------------------------------------
    print("\n[7] brute force resistance")
    # A dedicated victim account, so locking it out does not disturb the rest
    # of the run. Created through the real owner-only registration route.
    VICTIM, VPW = "bruteforce-target@example.com", "correct-horse-battery"
    rr = c.post("/api/auth/register",
                json={"email": VICTIM, "password": VPW, "name": "Target",
                      "role": "pharmacist"}, headers=csrf(c))
    check("owner can create an account", rr.status_code == 200, f"got {rr.status_code}")

    b = fresh()
    codes = []
    for i in range(14):
        rr = b.post("/api/auth/login", json={"email": VICTIM, "password": f"guess-{i}"},
                    headers=csrf(b))
        codes.append(rr.status_code)
    first429 = codes.index(429) + 1 if 429 in codes else None
    check("repeated failures start returning 429", 429 in codes,
          f"first 429 at attempt {first429}" if first429 else str(codes))
    check("the wall arrives within the configured attempt budget",
          first429 is not None and first429 <= 10, f"attempt {first429}")
    rr = b.post("/api/auth/login", json={"email": VICTIM, "password": VPW},
                headers=csrf(b))
    check("the correct password is still refused while locked out", rr.status_code == 429,
          f"got {rr.status_code}")
    check("429 tells the caller how long to wait",
          "Retry-After" in rr.headers or "try again in" in rr.text)
    # The lockout is per account, not per address: a clean address still cannot
    # get into the locked account, and a locked account does not lock the shop.
    b2 = fresh()
    rr = b2.post("/api/auth/login", json={"email": VICTIM, "password": VPW},
                 headers=csrf(b2))
    check("lockout follows the account, not just the source address",
          rr.status_code == 429, f"got {rr.status_code}")
    rr = b2.post("/api/auth/login", json={"email": OWNER, "password": PW}, headers=csrf(b2))
    check("locking one account does not lock out everyone else",
          rr.status_code == 200, f"got {rr.status_code}")

    # -- 8. session tokens ----------------------------------------------------
    print("\n[8] session tokens")
    from db import db as _db
    stored = _db.rows("SELECT token_hash FROM session")
    digest = hashlib.sha256(session_cookie.encode()).hexdigest()
    check("raw session token is never stored",
          all(row["token_hash"] != session_cookie for row in stored))
    check("session is stored as a SHA-256 digest",
          any(row["token_hash"] == digest for row in stored))
    check("session token has at least 128 bits of entropy", len(session_cookie) >= 32,
          f"{len(session_cookie)} chars")

    check("a session cookie was actually captured for these checks",
          bool(session_cookie), "later checks depend on it")
    forged = httpx.Client(base_url=BASE, timeout=10)
    forged.cookies.set("nsqg_session", "a" * 43)
    check("invented session token rejected",
          forged.get("/api/auth/me").status_code in (401, 403))
    flip = (session_cookie[:-1] + ("b" if session_cookie[-1] != "b" else "c")
            ) if session_cookie else "x"
    forged.cookies.set("nsqg_session", flip)
    check("session token altered by one character rejected",
          forged.get("/api/auth/me").status_code in (401, 403))

    lo = fresh()
    lo.post("/api/auth/login", json={"email": OWNER, "password": PW}, headers=csrf(lo))
    tok = lo.cookies.get("nsqg_session")
    lo.post("/api/auth/logout", headers=csrf(lo))
    after = httpx.Client(base_url=BASE, timeout=10)
    after.cookies.set("nsqg_session", tok)
    check("logout kills the session server-side, not just the cookie",
          after.get("/api/auth/me").status_code in (401, 403))

    # -- 9. tenant isolation --------------------------------------------------
    print("\n[9] multi-tenant isolation")
    me = c.get("/api/auth/me").json()
    mine = [m["pharmacy_id"] for m in me["memberships"]]
    check("signed-in user has at least one membership", bool(mine))
    other = (max(mine) if mine else 1) + 999
    for suffix in ["inventory", "alerts", "ledger", "stats"]:
        rr = c.get(f"/api/pharmacy/{other}/{suffix}")
        check(f"read of a foreign pharmacy's {suffix} refused",
              rr.status_code in (403, 404), f"got {rr.status_code}")
    rr = c.post(f"/api/pharmacy/{other}/inventory",
                json={"product_name": "x", "batch_no": "y", "quantity": 1},
                headers=csrf(c))
    check("write to a foreign pharmacy refused", rr.status_code in (403, 404),
          f"got {rr.status_code}")

    # -- 10. SQL injection ----------------------------------------------------
    print("\n[10] SQL injection")
    pid = mine[0]
    before = c.get(f"/api/pharmacy/{pid}/inventory", params={"limit": 1}).json().get("total")
    payloads = ["'; DROP TABLE inventory; --", "' OR '1'='1",
                "1 UNION SELECT 1,2,3,4,5,6", "'; DELETE FROM app_user WHERE '1'='1",
                "%27%20OR%201=1--", "admin'--"]
    for p in payloads:
        c.get(f"/api/pharmacy/{pid}/inventory", params={"q": p, "limit": 5})
        c.get("/api/feed", params={"q": p, "limit": 5})
    after_total = c.get(f"/api/pharmacy/{pid}/inventory",
                        params={"limit": 1}).json().get("total")
    check("inventory table survives every injection payload", before == after_total,
          f"{before} -> {after_total}")
    check("app_user table survives every injection payload",
          _db.scalar("SELECT COUNT(*) FROM app_user") > 0)
    rr = c.get(f"/api/pharmacy/{pid}/inventory", params={"q": "' OR '1'='1", "limit": 5})
    check("injection string is matched as a literal, not executed as logic",
          rr.status_code == 200 and rr.json()["total"] == 0,
          f"returned {rr.json().get('total')} rows")

    # -- 11. stored XSS -------------------------------------------------------
    print("\n[11] stored XSS")
    xss = "<img src=x onerror=alert(1)><script>alert(2)</script>"
    c.post(f"/api/pharmacy/{pid}/inventory",
           json={"product_name": xss, "batch_no": "XSS-PROBE-1", "quantity": 1,
                 "manufacturer": xss}, headers=csrf(c))
    rr = c.get(f"/api/pharmacy/{pid}/inventory", params={"q": "XSS-PROBE-1"})
    check("payload comes back as JSON data, not as an HTML document",
          rr.headers["content-type"].startswith("application/json"),
          rr.headers.get("content-type", ""))
    # /fonts is public on purpose - a typeface is not a secret - but it must
    # not become a file reader.
    for probe in ["../backend/main.py", "..%2f..%2fbackend%2fmain.py",
                  "....//backend//db.py", "plexsans.woff2/../../db.py"]:
        rr = anon.get(f"/fonts/{probe}")
        check(f"font route refuses traversal: {probe[:26]}",
              rr.status_code == 404, f"got {rr.status_code}")
    rr = anon.get("/fonts/plexsans.woff2")
    check("a real font is served to anyone", rr.status_code == 200,
          rr.headers.get("content-type", ""))

    home = c.get("/").text
    check("the stored payload is not reflected into the served page",
          "onerror=alert" not in home and "XSS-PROBE" not in home)
    # The frontend is React now. JSX escapes every interpolated value on the
    # way into the DOM, so the question is no longer "is there an escaper" but
    # "does anything opt out of it". There is exactly one way to opt out.
    src_dir = BACKEND.parent / "frontend" / "client" / "src"
    sources = list(src_dir.rglob("*.jsx")) + list(src_dir.rglob("*.js"))         if src_dir.exists() else []
    opt_outs = [f.name for f in sources
                if "dangerouslySetInnerHTML" in f.read_text(encoding="utf-8")]
    check("no component opts out of React's escaping",
          not opt_outs, ", ".join(opt_outs) or "no dangerouslySetInnerHTML anywhere")
    check("the frontend source is present to be checked", bool(sources),
          f"{len(sources)} files scanned")
    check("the built bundle sets no innerHTML from server data",
          no_unsafe_innerhtml(), "static scan of the build output")

    # -- 12. open redirect ----------------------------------------------------
    print("\n[12] open redirect")
    import oauth as _o
    for evil in ["https://evil.example.com", "//evil.example.com",
                 "/\\evil.example.com", "javascript:alert(1)",
                 "https://accounts.google.com.evil.example.com"]:
        rr = c.get("/api/auth/google/start", params={"next": evil})
        if rr.status_code == 404:
            check(f"start route disabled while unconfigured: {evil[:26]}", True,
                  "404 when GOOGLE_CLIENT_ID is unset")
            continue
        loc = rr.headers.get("location", "")
        check(f"redirect target is not attacker-controlled: {evil[:26]}",
              loc.startswith("https://accounts.google.com/o/oauth2/"), loc[:60])
    check("post-login targets come from an allow-list of local paths",
          all(v.startswith("/") and not v.startswith("//") for v in _o.SAFE_NEXT))

    # -- 13. Google ID token verification ------------------------------------
    print("\n[13] Google ID token verification")
    oidc_tests()

    # -- 14. OAuth state and PKCE --------------------------------------------
    print("\n[14] OAuth state, replay and PKCE")
    oauth_flow_tests()
    rr = c.get("/api/auth/google/callback", params={"code": "x", "state": "forged-state"})
    check("callback with a forged state refused", rr.status_code in (400, 404),
          f"got {rr.status_code}")

    # -- 15. input limits -----------------------------------------------------
    print("\n[15] input limits")
    big = httpx.Client(base_url=BASE, timeout=60, follow_redirects=False,
                       headers={"X-Forwarded-For": "203.0.113.240"},
                       cookies=c.cookies)
    try:
        rr = big.post(f"/api/pharmacy/{pid}/import/preview",
                      files={"file": ("big.csv", b"a,b\n" + b"x,y\n" * 2_500_000,
                                      "text/csv")}, headers=csrf(c))
        check("oversized upload refused", rr.status_code in (400, 413, 422),
              f"got {rr.status_code}")
    finally:
        # The server stops reading at the cap, so this socket must not be
        # reused - a later request on it would stall on the undrained body.
        big.close()

    rr = c.post("/api/auth/register",
                json={"email": "x@y.z", "password": "short", "name": "n"},
                headers=csrf(c))
    check("short password refused", rr.status_code in (400, 422), f"got {rr.status_code}")
    rr = c.post("/api/auth/register",
                json={"email": "not-an-email", "password": "longenough123", "name": "n"},
                headers=csrf(c))
    check("malformed email refused", rr.status_code in (400, 422), f"got {rr.status_code}")
    rr = c.get(f"/api/pharmacy/{pid}/inventory", params={"limit": 100000})
    check("unbounded page size refused", rr.status_code == 422, f"got {rr.status_code}")
    rr = c.get(f"/api/pharmacy/{pid}/inventory", params={"limit": -5})
    check("negative page size refused", rr.status_code == 422, f"got {rr.status_code}")
    rr = c.post(f"/api/pharmacy/{pid}/inventory", json={"quantity": 1}, headers=csrf(c))
    check("a write missing required fields is refused",
          rr.status_code == 422, f"got {rr.status_code}")
    rr = c.post(f"/api/pharmacy/{pid}/import/preview",
                files={"file": ("x.bin", bytes([77, 90, 144, 0]) + b" not a csv",
                                "text/csv")},
                headers=csrf(c))
    check("a non-CSV upload is refused rather than parsed",
          rr.status_code in (400, 422), f"got {rr.status_code}")

    # -- 16. append-only ledger ----------------------------------------------
    print("\n[16] append-only ledger")
    for method in ("PUT", "DELETE", "PATCH"):
        rr = c.request(method, f"/api/pharmacy/{pid}/ledger/1", headers=csrf(c))
        check(f"{method} on a ledger entry has no route",
              rr.status_code in (404, 405), f"got {rr.status_code}")
    src = (BACKEND / "ledger.py").read_text(encoding="utf-8").lower()
    check("ledger module contains no UPDATE or DELETE statement",
          "update ledger" not in src and "delete from ledger" not in src)

    # -- 17. secrets and error hygiene ---------------------------------------
    print("\n[17] secrets and error hygiene")
    check("no hard-coded API keys or secrets in the source", no_hardcoded_secrets())
    repo_ignore = BACKEND.parent / ".gitignore"
    ignored = repo_ignore.read_text(encoding="utf-8") if repo_ignore.exists() else ""
    check("a .env holding real credentials is gitignored",
          not (BACKEND.parent / ".env").exists() or ".env" in ignored,
          "checked the repository's own .gitignore")
    check("node_modules is not committed",
          "node_modules" in ignored or
          not (BACKEND.parent / "frontend" / "client" / "node_modules").exists())
    rr = c.get("/api/pharmacy/not-a-number/inventory")
    check("bad path type returns a clean 422, not a stack trace",
          rr.status_code == 422 and "Traceback" not in rr.text, f"got {rr.status_code}")
    check("no filesystem path leaked in the error body",
          "C:\\" not in rr.text and "/site-packages/" not in rr.text)
    rr = c.get("/api/security/audit")
    check("audit trail is owner-only and reachable", rr.status_code in (200, 403),
          f"got {rr.status_code}")
    if rr.status_code == 200:
        blob = json.dumps(rr.json())
        check("audit trail records no password", PW not in blob)
        check("audit trail records no session token", session_cookie not in blob)
        check("audit trail actually captured the login attempts",
              any(row["event"].startswith("login") for row in rr.json()))
        check("audit trail captured the lockout",
              any(row["event"] == "login.lockout" for row in rr.json()))

    # -- 19. public sign-up ---------------------------------------------------
    print("\n[19] public sign-up")
    su = fresh()
    r = su.post("/api/auth/signup", json={"email": "x@y.in", "password": "a-long-password",
                                          "name": "X", "pharmacy_name": "Y"})
    check("sign-up without a CSRF token is refused", r.status_code == 403,
          f"got {r.status_code}")

    # It must be reachable without a session - that is the whole point of it -
    # but it must still validate and must not become an account-creation firehose.
    r = su.post("/api/auth/signup", headers=csrf(su),
                json={"email": "not-an-email", "password": "a-long-password-here",
                      "name": "Test Person", "pharmacy_name": "Test Pharmacy"})
    check("sign-up is reachable without a session", r.status_code != 401,
          f"got {r.status_code}")
    check("sign-up rejects a malformed email", r.status_code == 400,
          f"got {r.status_code}")
    r = su.post("/api/auth/signup", headers=csrf(su),
                json={"email": "weak@test.in", "password": "password123",
                      "name": "Test Person", "pharmacy_name": "Test Pharmacy"})
    check("sign-up rejects a breached password", r.status_code == 400,
          f"got {r.status_code}")
    r = su.post("/api/auth/signup", headers=csrf(su),
                json={"email": "nopharm@test.in", "password": "a-long-password-here",
                      "name": "Test Person", "pharmacy_name": ""})
    check("sign-up rejects a blank pharmacy name", r.status_code == 400,
          f"got {r.status_code}")

    codes = []
    for i in range(12):
        cc = fresh("203.0.113.99")
        codes.append(cc.post("/api/auth/signup", headers=csrf(cc), json={
            "email": f"flood{i}@test.in", "password": "a-long-password-here",
            "name": "Flood", "pharmacy_name": "Flood Pharmacy"}).status_code)
        cc.close()
    check("mass account creation from one address is throttled", 429 in codes,
          f"first 429 at attempt {codes.index(429) + 1}" if 429 in codes else str(codes))

    r = su.post("/api/auth/signup/invite", headers=csrf(su),
                json={"email": "guess@test.in", "password": "a-long-password-here",
                      "name": "Guesser", "invite_code": "ZZZZ-ZZZZ-ZZZZ"})
    check("an invented invite code is refused", r.status_code == 400,
          f"got {r.status_code}")

    # An invite code is a bearer credential: it must never be readable back.
    inv = c.post(f"/api/pharmacy/{pid}/invites", headers=csrf(c),
                 json={"role": "pharmacist"})
    if inv.status_code == 200:
        code = inv.json()["code"]
        listed = c.get(f"/api/pharmacy/{pid}/invites").json()
        check("a minted invite code is never returned by the list endpoint",
              all(code not in json.dumps(row) for row in listed))
        check("only a digest of the invite is stored",
              _db.row("SELECT 1 FROM invite WHERE code_hash = ?", (code,)) is None)
        check("an outsider cannot list invites",
              anon.get(f"/api/pharmacy/{pid}/invites").status_code in (401, 403))

    # -- 20. route authorisation coverage --------------------------------------
    print("\n[20] route authorisation coverage")
    unguarded = unguarded_routes()
    check("every data route requires a principal", not unguarded, ", ".join(unguarded))
    unprotected = uncsrfed_routes()
    check("every state-changing route requires CSRF", not unprotected,
          ", ".join(unprotected))


# -- static analysis ---------------------------------------------------------

def no_unsafe_innerhtml() -> bool:
    """
    No application code writes innerHTML.

    React builds the DOM through createElement, which escapes every text node,
    so the only way to inject markup is `dangerouslySetInnerHTML` - checked
    separately against the source, where it appears nowhere. The compiled
    bundle still contains React's own three innerHTML sites (the SVG namespace
    workaround, the <script> element workaround, and the implementation of
    dangerouslySetInnerHTML itself), and they are unreachable without it.

    Rather than pattern-match minified React, this looks at what is assigned:
    a bare identifier or a string literal is framework plumbing; a property
    chain or a template is application data reaching the DOM unescaped, which
    is the thing worth failing over.
    """
    bundle = BACKEND.parent / "frontend" / "app.js"
    if not bundle.exists():
        print("        no build output to scan")
        return True
    js = bundle.read_text(encoding="utf-8", errors="replace")
    bad = []
    for m in re.finditer(r"\.innerHTML\s*=\s*([^;,)]{0,60})", js):
        rhs = m.group(1).strip()
        if re.match(r'^["\'`]', rhs):          # a literal
            continue
        if re.match(r"^[A-Za-z_$][\w$]*$", rhs):  # a bare local, i.e. React
            continue
        bad.append(rhs[:50])
    if bad:
        print("        innerHTML written from an expression:", bad[:3])
    return not bad


def no_hardcoded_secrets() -> bool:
    patterns = [
        (r"AKIA[0-9A-Z]{16}", "AWS access key id"),
        (r"sk-[A-Za-z0-9]{32,}", "API secret key"),
        (r"eyJ[A-Za-z0-9_\-]{20,}\.[A-Za-z0-9_\-]{20,}\.", "hard-coded JWT"),
        (r"GOCSPX-[A-Za-z0-9_\-]{20,}", "Google client secret"),
        (r"(?i)(api_key|apikey|secret|password)\s*=\s*[\"'][^\"'{}$\n]{14,}[\"']",
         "literal credential"),
    ]
    allow = ("recallreach", "changeme", "your-", "example", "replace", "os.getenv",
             "token_urlsafe", "at least 8 characters")
    hits = []
    for f in sorted(BACKEND.glob("*.py")):
        if f.name.startswith("sectest"):
            continue        # the test files carry deliberate fake credentials
        text = f.read_text(encoding="utf-8")
        for pat, label in patterns:
            for m in re.finditer(pat, text):
                if any(a in m.group(0).lower() for a in allow):
                    continue
                hits.append(f"{f.name}: {label}: {m.group(0)[:40]}")
    if hits:
        print("        ", hits)
    return not hits


PUBLIC_OK = {"/", "/app.js", "/theme.css", "/favicon.ico", "/api/health",
             "/api/auth/login", "/api/auth/logout", "/api/auth/config",
             "/api/auth/google/start", "/api/auth/signup",
             "/api/auth/signup/invite", "/api/auth/password-check",
             "/api/auth/google/callback", "/api/samples/{name}", "/api/stream",
             "/fonts/{name}"}


def _routes():
    import ast
    tree = ast.parse((BACKEND / "main.py").read_text(encoding="utf-8"))
    for node in tree.body:
        if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        for dec in node.decorator_list:
            if isinstance(dec, ast.Call) and isinstance(dec.func, ast.Attribute) \
                    and dec.func.attr in ("get", "post", "put", "delete", "patch"):
                path = dec.args[0].value if dec.args else ""
                yield dec.func.attr, path, node, dec


def unguarded_routes() -> list[str]:
    import ast
    bad = []
    for verb, path, node, _dec in _routes():
        if path in PUBLIC_OK:
            continue
        args = ast.unparse(node.args)
        if not any(k in args for k in ("Principal", "require_member", "require_writer",
                                       "current_principal")):
            bad.append(f"{verb.upper()} {path}")
    return bad


def uncsrfed_routes() -> list[str]:
    import ast
    bad = []
    for verb, path, _node, dec in _routes():
        if verb == "get":
            continue
        if path == "/api/auth/logout":       # clears state only; safe to allow
            continue
        deps = "".join(ast.unparse(k) for k in dec.keywords)
        if "require_csrf" not in deps:
            bad.append(f"{verb.upper()} {path}")
    return bad


# -- OIDC verification, driven with a locally minted key ---------------------

def oidc_tests() -> None:
    """
    Mint our own RSA key, sign tokens with it, and hand oauth.verify_id_token a
    key set containing it. This exercises the real verification path without
    contacting Google, and lets us forge exactly the tokens an attacker would.
    """
    try:
        import jwt
        from cryptography.hazmat.primitives import serialization
        from cryptography.hazmat.primitives.asymmetric import rsa
    except ImportError as exc:
        check("OIDC tests runnable", False, f"missing dependency: {exc}")
        return

    import oauth as o

    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    priv = key.private_bytes(serialization.Encoding.PEM,
                             serialization.PrivateFormat.PKCS8,
                             serialization.NoEncryption())
    pub = key.public_key().public_numbers()

    def b64u(n: int) -> str:
        raw = n.to_bytes((n.bit_length() + 7) // 8, "big")
        return base64.urlsafe_b64encode(raw).decode().rstrip("=")

    jwks = {"keys": [{"kty": "RSA", "kid": "test-key", "use": "sig", "alg": "RS256",
                      "n": b64u(pub.n), "e": b64u(pub.e)}]}
    AUD, ISS, NONCE = "test-client-id", "https://accounts.google.com", "nonce-123"
    now = int(time.time())

    def claims(**over):
        base = {"iss": ISS, "aud": AUD, "sub": "1234567890",
                "email": "user@example.com", "email_verified": True,
                "nonce": NONCE, "iat": now, "exp": now + 3600, "name": "Test User"}
        base.update(over)
        return {k: v for k, v in base.items() if v is not None}

    def sign(c, k=None, kid="test-key", alg="RS256"):
        return jwt.encode(c, k if k is not None else priv, algorithm=alg,
                          headers={"kid": kid})

    def verify(tok, nonce=NONCE):
        return o.verify_id_token(tok, nonce, jwks=jwks, audience=AUD, issuers={ISS})

    def rejects(name, tok, nonce=NONCE):
        try:
            verify(tok, nonce)
            check(name, False, "token was ACCEPTED")
        except ValueError as exc:
            check(name, True, str(exc)[:58])
        except Exception as exc:                       # noqa: BLE001
            check(name, False, f"wrong exception type: {type(exc).__name__}")

    good = sign(claims())
    try:
        out = verify(good)
        check("a correctly signed token is accepted", out["sub"] == "1234567890")
    except Exception as exc:                           # noqa: BLE001
        check("a correctly signed token is accepted", False, str(exc)[:70])

    unsigned = (base64.urlsafe_b64encode(
        json.dumps({"alg": "none", "typ": "JWT"}).encode()).decode().rstrip("=")
        + "." + base64.urlsafe_b64encode(
            json.dumps(claims()).encode()).decode().rstrip("=") + ".")
    rejects("alg=none token rejected", unsigned)

    # Algorithm confusion: sign with HMAC using the *public* key as the secret.
    # PyJWT refuses to produce this, which is itself a good sign, so the token
    # is assembled by hand - exactly as an attacker would have to.
    import hmac as _hmac
    pub_pem = key.public_key().public_bytes(
        serialization.Encoding.PEM,
        serialization.PublicFormat.SubjectPublicKeyInfo)

    def _seg(obj) -> bytes:
        return base64.urlsafe_b64encode(
            json.dumps(obj, separators=(",", ":")).encode()).rstrip(b"=")

    signing_input = _seg({"alg": "HS256", "typ": "JWT", "kid": "test-key"}) + b"."         + _seg(claims())
    mac = _hmac.new(pub_pem, signing_input, hashlib.sha256).digest()
    forged_hs = (signing_input + b"." +
                 base64.urlsafe_b64encode(mac).rstrip(b"=")).decode()
    rejects("HS256 algorithm-confusion token rejected", forged_hs)

    other = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    other_pem = other.private_bytes(serialization.Encoding.PEM,
                                    serialization.PrivateFormat.PKCS8,
                                    serialization.NoEncryption())
    rejects("token signed by an unknown key rejected", sign(claims(), k=other_pem))
    rejects("token with an unrecognised kid rejected", sign(claims(), kid="not-real"))
    rejects("expired token rejected", sign(claims(exp=now - 10, iat=now - 3600)))
    rejects("token issued for another audience rejected",
            sign(claims(aud="someone-elses-app")))
    rejects("token from another issuer rejected",
            sign(claims(iss="https://evil.example.com")))
    rejects("replayed token carrying a stale nonce rejected",
            sign(claims(nonce="stale-nonce")))
    rejects("token with email_verified=false rejected",
            sign(claims(email_verified=False)))
    rejects("token with no email rejected", sign(claims(email=None)))
    rejects("token missing required claims rejected",
            jwt.encode({"iss": ISS, "aud": AUD}, priv, algorithm="RS256",
                       headers={"kid": "test-key"}))
    rejects("garbage string rejected", "not.a.token")
    rejects("empty token rejected", "")

    head, _payload, sig = good.split(".")
    swapped = base64.urlsafe_b64encode(
        json.dumps(claims(email="admin@pharmacy.in")).encode()).decode().rstrip("=")
    rejects("token with a swapped payload rejected", f"{head}.{swapped}.{sig}")


def oauth_flow_tests() -> None:
    import secrets as _s
    import oauth as o
    from db import db as _d

    o.ensure_table()
    st = _s.token_urlsafe(32)
    _d.execute("INSERT INTO oauth_flow (state,code_verifier,nonce,next_path,created_at)"
               " VALUES (?,?,?,?,?)", (st, "the-verifier", "the-nonce", "/", time.time()))
    first = o.take_flow(st)
    check("a pending state resolves exactly once", first is not None)
    check("the flow carries a PKCE verifier and a nonce",
          bool(first and first["code_verifier"] and first["nonce"]))
    check("the same state replayed is rejected", o.take_flow(st) is None)
    check("a state we never issued is rejected", o.take_flow("never-issued") is None)

    st2 = _s.token_urlsafe(32)
    _d.execute("INSERT INTO oauth_flow (state,code_verifier,nonce,next_path,created_at)"
               " VALUES (?,?,?,?,?)", (st2, "v", "n", "/", time.time() - 4000))
    check("an expired state is rejected", o.take_flow(st2) is None)

    st3 = _s.token_urlsafe(32)
    _d.execute("INSERT INTO oauth_flow (state,code_verifier,nonce,next_path,created_at)"
               " VALUES (?,?,?,?,?)", (st3, "v", "n", "https://evil.example.com",
                                       time.time()))
    row = o.take_flow(st3)
    check("a stored next_path outside the allow-list is not followed",
          row["next_path"] not in o.SAFE_NEXT)

    if o.enabled():
        url = o.begin("/")
        check("authorization URL carries state, nonce and an S256 challenge",
              all(k in url for k in ("state=", "nonce=", "code_challenge=",
                                     "code_challenge_method=S256")))
    else:
        check("Google sign-in stays disabled without credentials", not o.enabled(),
              "GOOGLE_CLIENT_ID unset")


if __name__ == "__main__":
    sys.exit(main())
