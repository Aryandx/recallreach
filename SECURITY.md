# Security

RecallReach handles a pharmacy's stock register, links it to CDSCO
Not-of-Standard-Quality findings, and produces a recall register that an
inspector may later read. That makes three things worth protecting: **the
register** (a competitor should not see what a shop stocks), **the ledger** (its
value comes entirely from being unalterable), and **the accounts** (a session
here can stop the sale of medicine).

This document records what has been done, how each control was verified, and —
in the last section — what has *not* been done and why. Nothing below is
aspirational: every claim is checked by `backend/sectest.py`, which attacks a
running server over HTTP rather than asserting that a function returns what it
was written to return.

```
python backend/sectest.py
    155 passed, 0 failed
```

---

## 1. Threat model

The realistic attacker is not a nation state. It is, in rough order of
likelihood:

| Who | What they try | Where it is stopped |
|---|---|---|
| Someone who finds the URL | Reads the dashboard without signing in | §3 — every data route requires a session |
| A curious or disgruntled staff member | Reads or edits another shop's stock, or quietly deletes a ledger entry | §4 multi-tenancy, §8 append-only ledger |
| A credential-stuffing script | Sprays leaked passwords at the login | §6 rate limiting and lockout |
| A malicious link in a WhatsApp group | Makes a signed-in pharmacist's browser POST an action | §5 CSRF, SameSite cookies |
| Someone who obtains a database copy | Replays sessions, cracks passwords | §2 — scrypt hashes, tokens stored only as digests |
| A supplier of bad CSV data | Injects SQL or script through a product name | §7 injection and XSS |

**Explicitly out of scope:** an attacker with operating-system access to the
machine running the application. Once someone can read `data/recallreach.db`
directly, application-level controls are over. The mitigation there is
operational — disk encryption and physical control of the counter PC — and it is
stated in §13 rather than pretended away.

---

## 2. Authentication

### Passwords

Hashed with **scrypt**, `n=2^14, r=8, p=1, dklen=32`, a fresh 16-byte random salt
per password, stored as `scrypt$n$r$p$salt$hash` so the parameters travel with
the hash and can be raised later without invalidating existing accounts. The
comparison is `hmac.compare_digest`, not `==`, because a byte-by-byte comparison
leaks the hash one byte at a time to anyone who can measure it.

scrypt rather than PBKDF2 because it is memory-hard: a GPU farm gets far less
advantage. `n=2^14` costs roughly 80 ms on the hardware this runs on — slow
enough to make offline cracking expensive, fast enough that a pharmacist in a
hurry does not notice.

### Sessions

- 32 bytes from `secrets.token_urlsafe` — 256 bits of entropy, from the OS CSPRNG.
- Stored **only as a SHA-256 digest**. A stolen database dump yields no usable
  session. *(Verified: the suite computes the digest of a live cookie and
  confirms the raw value appears nowhere in the `session` table.)*
- `HttpOnly` — script cannot read it, so an XSS bug cannot become account theft.
- `SameSite=Lax` — a cross-site POST does not carry it.
- `Secure` when `COOKIE_SECURE=true` (see §9).
- 14-day expiry, checked on every request, with expired rows deleted on sight
  and swept by the scheduler.
- Logout deletes the row server-side. Clearing a cookie is not logging out; a
  copied cookie would still work. *(Verified: after logout, a client replaying
  the captured token is refused.)*
- `revoke_all_sessions(user_id)` exists for role changes and account disabling —
  without it, someone demoted from owner keeps owner rights until their cookie
  happens to expire.

### Account enumeration

A login failure returns exactly `email or password is incorrect`, with the same
status code, for an unknown address and for a wrong password. Registration is
owner-only, so it cannot be used as an oracle either.

Uniform messages are not enough on their own — **timing gives it away**. An
early version of this code returned in **5 ms** for an account that had no
password hash (a Google-only account) against **160–340 ms** for every other
path. That difference identified those accounts from the outside. The fix runs
exactly one scrypt verification on every attempt, against a dummy hash built at
import when there is no real one:

```python
stored = user["password_hash"] if (user and user.get("password_hash")) else _DUMMY_HASH
ok = verify_password(password, stored)
if not user or not user.get("password_hash") or not ok:
    raise ValueError("email or password is incorrect")
```

Measured after the fix, over five samples each: **76 ms for an unknown address
against 79 ms for a known one — a 4% spread.** The suite fails the build if the
spread exceeds 50% of the mean.

### Google sign-in (OpenID Connect)

Written out in `backend/oauth.py` rather than pulled from a library, so that
every check an OIDC client is *required* to make is visible and individually
testable. Disabled entirely unless `GOOGLE_CLIENT_ID` and `GOOGLE_CLIENT_SECRET`
are set — the application runs fully with no configuration.

| Control | Why it is there |
|---|---|
| **state**, random and single-use | An attacker cannot make your browser complete *their* login. Deleted on read, so a replayed callback finds nothing. |
| **PKCE**, S256 | An intercepted authorization code is useless without the verifier, which never leaves the server. |
| **nonce**, echoed in the ID token | Blocks replay of a token minted for a different login. |
| **RS256 only** | `alg=none` and HMAC-with-the-public-key are the classic JWT bypasses. Any algorithm other than RS256 is refused before the signature is even examined. |
| **iss / aud / exp** | A token for another application, or an expired one, is not proof of anything here. |
| **email_verified** | Google will assert an unverified address. Accepting one lets an attacker claim someone else's email. |
| **Signature against Google's published keys**, cached one hour, never pinned | Google rotates keys; pinning would break sign-in, and skipping verification would make the token a string the attacker chose. |
| **Subject-first account linking** | Matching on `google:{sub}` before email. An email can be reassigned inside a Workspace domain; a later owner of the address must not inherit the earlier owner's account. |
| **Pending flows stored server-side** | A cookie the client can replay defeats the single-use property of state. Expires after 10 minutes and is swept. |

A Google-created account has **no password hash at all**, and
`verify_password` refuses an empty hash explicitly rather than relying on a parse
failure. *(Verified: four password guesses against a Google-only account,
including the empty string, are all refused.)*

`sectest_google.py` drives the real `/api/auth/google/start` and
`/api/auth/google/callback` routes against a **locally minted identity
provider** — our own RSA key, our own key set, our own signed tokens. Only Google
is substituted; every line of verification logic is production code. That test
covers the happy path, replay, forged state, cancelled consent, nonce
mismatch, unverified email, disabled account, subject-first linking, and four
open-redirect attempts.

---

## 3. Authorisation

Two dependencies are the only ways to obtain a pharmacy id inside a route:
`require_member` (read) and `require_writer` (write). Both derive the answer from
the **session**, never from the request:

> A path parameter is a request from the client, not a fact.

Roles are `owner`, `pharmacist`, `inspector`. Inspector is read-only by design —
an inspector reads the register, they do not act on a shop's stock.

`/api/security/audit` is owner-only, because it names other users.

**A route cannot silently skip this.** The suite parses `main.py` with `ast`,
lists every route, and fails if any route outside a small explicit public
allow-list takes no principal. Every route claimed public is *also* probed
anonymously, so the allow-list cannot be used to hide a mistake.

---

## 4. Multi-tenancy

Requesting another pharmacy's data returns **404, not 403** — telling an outsider
that a pharmacy exists is itself a disclosure. Verified against reads of
inventory, alerts, ledger and stats, and against a write.

When the Postgres/Supabase path is used, `docs/supabase_rls.sql` adds row-level
security as a second, independent layer, so a mistake in application code is not
the only thing standing between two tenants.

---

## 5. CSRF

Two layers.

1. `SameSite=Lax` on the session cookie, which already stops a cross-site form
   POST from carrying it.
2. **Double-submit tokens.** The server sets `nsqg_csrf` in a cookie that *is*
   readable by script, and requires the same value echoed in an `X-CSRF-Token`
   header. Another origin can neither read the cookie nor set the header, so it
   cannot produce the pair. Compared with `hmac.compare_digest`.

The token is issued on the **first page load**, not at login, because
registration and sign-in are themselves state-changing POSTs that have to carry
one. It is rotated when a session is issued.

Every state-changing route carries `dependencies=[Depends(require_csrf)]` —
including login itself, which blocks login-CSRF (forcing a victim's browser into
*the attacker's* account so their actions land in the attacker's ledger). The
suite parses the route table and fails if any non-GET route lacks the
dependency. Logout is the single deliberate exception: it only clears state.

---

## 6. Rate limiting and brute force

Two separate mechanisms, because they stop different attacks:

- **Per-address sliding window.** 300 requests/60 s for the API, 8/300 s for
  login and for starting a Google sign-in. A deque of timestamps per key, old
  entries discarded on read, so memory is bounded by *active callers* rather
  than total traffic. The SSE stream is exempt: it is one long-lived request,
  and counting it would let a single open dashboard exhaust the window.
- **Per-account lockout.** 8 failures locks the account for 900 s.

One address spraying many accounts is caught by the limiter; a botnet grinding
one account is caught by the lockout. *(Verified: the wall arrives on attempt 9;
the correct password is still refused during lockout; a clean source address
still cannot get into the locked account; and locking one account does not lock
out anyone else.)*

`X-Forwarded-For` is trusted **only** when `TRUST_PROXY=true`. Otherwise any
client could walk straight past the limiter by sending a fresh value on every
request.

---

## 7. Injection and cross-site scripting

**SQL.** Every query uses bound parameters. Four `f`-string SQL sites exist
(`main.py:314`, `migrations.py:42/66/73`, `seed.py:56`); each interpolates a
hardcoded table or column identifier — never request data — because SQL
placeholders cannot bind an identifier. Values in those same statements are
still bound. *(Verified: six payloads, including `'; DROP TABLE inventory; --`
and `' OR '1'='1`, are fired at the search endpoints; the tables survive, and
`' OR '1'='1` returns **0 rows** — proving it was matched as a literal rather
than executed as logic.)*

**XSS.** The API returns JSON, never interpolated HTML. In the browser, every
server value passes through `esc()` before reaching markup. During this review
`esc()` was found to escape `& < > "` but **not** the single quote, which would
matter for any single-quoted attribute; it now escapes all five.

The suite stores `<img src=x onerror=alert(1)><script>alert(2)</script>` as a
product name, confirms it comes back as JSON data and is not reflected into the
served page, and then **statically scans `app.js` for every `innerHTML`
assignment**, failing on any interpolation not passed through an escaper. That
scan only trusts a helper after confirming the helper's own body calls `esc()`,
so renaming or rewriting one cannot quietly widen the safe list.

**CSP** is the backstop, and contains no external origin at all — no CDN, no font
host, no analytics:

```
default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline';
img-src 'self' data:; font-src 'self'; connect-src 'self'; form-action 'self';
frame-ancestors 'none'; base-uri 'none'; object-src 'none'
```

`script-src` has **no** `unsafe-inline`, which is the direction that matters.
`style-src` does, because the interface sets a handful of element styles
directly. `connect-src 'self'` means a successful injection has nowhere to send
what it steals.

---

## 8. The ledger

The recall register's value comes from being unalterable, so immutability is
enforced in four places rather than trusted once:

1. No update or delete route exists. *(Verified: PUT, PATCH and DELETE on a
   ledger entry all return 404/405.)*
2. `ledger.py` contains no `UPDATE` or `DELETE` statement — checked by the suite,
   so a future edit that adds one fails the build.
3. On Postgres, RLS grants `INSERT` and `SELECT` only, with a trigger blocking
   the rest.
4. The actor on every entry comes from the **session**, not the request body, so
   an action cannot be attributed to someone else.

---

## 9. Transport, headers and cookies

Every response carries:

| Header | Value | Stops |
|---|---|---|
| `Content-Security-Policy` | as above | XSS, exfiltration, clickjacking |
| `X-Content-Type-Options` | `nosniff` | MIME confusion |
| `X-Frame-Options` | `DENY` | clickjacking (older browsers) |
| `Referrer-Policy` | `no-referrer` | leaking URLs to third parties |
| `Permissions-Policy` | geolocation, mic, camera, payment all `()` | silent capability use |
| `Cross-Origin-Opener-Policy` | `same-origin` | cross-window tampering |
| `Cross-Origin-Resource-Policy` | `same-origin` | cross-origin reads |
| `Cache-Control` | `no-store` | an authenticated response cached by a proxy |
| `Strict-Transport-Security` | 1 year, `includeSubDomains` | downgrade to HTTP |

HSTS is emitted **only** when `COOKIE_SECURE=true`. Sending it from a local HTTP
demo would pin `127.0.0.1` to HTTPS in the presenter's browser and break every
other local project on that machine.

**TLS is terminated by the platform, not by this application.** On Render, Fly or
any reverse proxy it is automatic; set `COOKIE_SECURE=true` and `TRUST_PROXY=true`
there. Running the bundled `.exe` on a counter PC is HTTP on `127.0.0.1`, which
never leaves the machine.

---

## 10. Secrets

Nothing is hardcoded. Every credential is read from the environment at import:
`SUPABASE_JWT_SECRET`, `GOOGLE_CLIENT_ID`, `GOOGLE_CLIENT_SECRET`, `AWS_*`,
`DATABASE_URL`. `.env` is gitignored and no `.env` is committed. The bootstrap
password applies only to a freshly created database and is **printed to the
console on purpose** — a demo that requires reading source code to find the login
is a demo that fails on stage.

The suite greps every backend module for AWS key ids, `sk-` keys, embedded JWTs,
`GOCSPX-` client secrets and literal credential assignments, and fails on a hit.

Error responses are generic. A failed Google verification returns
`Google sign-in could not be verified`; the specific reason goes to the audit
trail, not to the caller. Provider response bodies are never echoed, since they
can contain request content. *(Verified: no stack trace and no filesystem path
appears in any error body.)*

---

## 11. Audit trail

`auth_audit` records every authentication-relevant event — success, failure,
lockout, logout, and each Google outcome — with time, event, identifier, source
address, user agent and a short detail. It **never** records a password, a token,
or a token prefix: if this table leaks, it must not help anyone get in.

This is also the regulatory answer. CDSCO Good Distribution Practice expects a
recall to be traceable to a person and a time; the audit trail plus the
append-only ledger is what makes "who stopped this sale, and when" answerable
months later.

**A second bug the suite found:** `/api/import/preview` accepted an
executable. The CSV parser falls back to `latin-1`, which decodes *any* byte
sequence by design — right for a mangled billing export, wrong for a `.zip`.
Binary was therefore parsed into nonsense rows and returned `200`. It now fails
closed on a NUL byte or on a sample that is more than 5% unreadable, with a
message naming what to do instead, and both import routes turn that into a
`400`.

**A bug found by writing this section:** `ensure_audit_table()` was defined and
never called, while `audit()` swallowed its own exceptions — so the table did not
exist and **every authentication event was being silently discarded**. It was
found because the test suite read the audit endpoint back and got nothing. Fixed
two ways: table creation is now recorded migration **v5** rather than a side
effect, and a failing audit write now prints a warning once instead of failing
silently. An audit trail that fails quietly is worse than none, because it is
trusted.

---

## 12. Dependencies

`pip-audit` is run against the shipped tree. At the time of writing it found real
advisories in what was installed, and they were fixed rather than noted:

| Package | Was | Now | Advisories cleared |
|---|---|---|---|
| starlette | 0.41.3 | 1.6.0 | PYSEC-2026-248, -249, -1941, -1942, -2280, -2281 |
| cryptography | 46.0.7 | 50.0.0 | PYSEC-2026-3552, -3553, -3554, GHSA-537c-gmf6-5ccf |
| urllib3 | 2.6.3 | 2.7.0 | PYSEC-2026-141, -142 |
| idna | 3.11 | 3.19 | PYSEC-2026-215 |
| fastapi | 0.115.5 | 0.141.1 | (carried by the starlette bump) |

`requirements.txt` now sets floors **where a lower version carries a published
advisory**, with the advisory id in a comment next to it, so the reason survives
the next person to read the file. After upgrading, the full 90-check application
self-test still passes and accuracy is unchanged (precision 91.1%, recall 90.0%,
F1 0.906), so the bumps are verified rather than assumed.

```
python -m pip_audit -r requirements.txt
    No known vulnerabilities found
```

---

## 13. What has NOT been done

Listing controls is easy; the useful half of a security document is the part
that says where the edges are.

| Not done | Why, and what would change it |
|---|---|
| **Multi-factor authentication** | The single largest remaining gap. A stolen password is still a full compromise. TOTP is the right next step: a `totp_secret` column, enrolment for owners, verification after the password check. Not built because it needs an enrolment and recovery flow that is worse than useless if half-finished. |
| **Password reset / email verification** | No self-service reset exists. An owner sets passwords. Adding reset means adding single-use, expiring, hashed tokens — the same care as sessions — and it is not in yet. |
| **Distributed rate limiting** | Limiter state is in memory. Correct for one process; **wrong behind a load balancer**, where N instances would permit N times the intended rate. Swap in Redis before scaling out. |
| **Secret rotation / a managed vault** | Secrets come from environment variables. No rotation schedule, no KMS. Adequate for one deployment; not for a fleet. |
| **CI/CD security** | There is no pipeline yet, so there is nothing to harden and nothing to claim. When one is added, `sectest.py` and `pip-audit` should both gate merges — they are written to exit non-zero. |
| **Webhook replay protection** | Listed in the brief; **not applicable** — the application exposes no webhook. CDSCO is polled outbound every four hours. If an inbound webhook is ever added it needs a signature and a timestamp window. |
| **Race conditions on writes** | Import and alert creation are not transactionally serialised against each other. SQLite's write lock makes this very unlikely in single-shop use, and no corruption has been observed across repeated import runs, but it is not *proven* safe and is not claimed to be. |
| **Independent penetration test** | Everything here is self-tested. Self-testing finds the bugs you thought of. A third party finds the ones you did not, and no third party has looked at this. |
| **DDoS protection, WAF, SIEM** | Infrastructure concerns, deliberately outside an application that a pharmacy runs on one PC. A hosted deployment should sit behind the platform's own protection. |
| **Encryption at rest** | The SQLite file is not encrypted. An attacker with the disk has the register. Mitigation is operational: full-disk encryption and physical control of the machine. Passwords and session tokens are separately hashed, so even a stolen file yields no usable credentials. |
| **PII minimisation review** | The register holds product, batch, quantity and supplier — commercial data, not patient data. **No patient names, prescriptions or health records are stored anywhere in the system**, which is the single most important PII fact here and is a design decision, not an accident. Staff email addresses and login timestamps are the only personal data held. |

---

## 14. Parameter checklist

Against the security parameters the brief listed:

| Parameter | Status | Where |
|---|---|---|
| Authentication implemented | Yes — scrypt, hashed sessions | §2 |
| Google / federated sign-in | Yes — OIDC, PKCE, nonce, RS256-only | §2 |
| Multi-factor authentication | **No** — stated gap | §13 |
| Session management and expiry | Yes | §2 |
| Account enumeration prevented | Yes, including timing | §2 |
| Brute-force protection | Yes — limiter + lockout | §6 |
| Rate limiting | Yes — per address and per account | §6 |
| Authorisation on every endpoint | Yes — enforced by an AST check | §3 |
| Unsecured endpoints | None — every claimed-public route is probed anonymously | §3 |
| Multi-tenant isolation | Yes — session-derived, 404 not 403, plus RLS | §4 |
| CSRF protection | Yes — SameSite + double-submit on every write | §5 |
| SQL injection | Yes — bound parameters, tested | §7 |
| XSS | Yes — escaped output, CSP without inline script | §7 |
| Open redirect | Yes — allow-listed targets | §2, §7 |
| Clickjacking | Yes — `frame-ancestors 'none'`, `X-Frame-Options` | §9 |
| HTTPS / TLS | Platform-terminated; HSTS when enabled | §9 |
| Secure cookie flags | Yes — HttpOnly, SameSite, Secure when HTTPS | §2, §9 |
| Security headers | Yes — nine headers on every response | §9 |
| Secrets management | Yes — environment only, scanned for leaks | §10 |
| Error handling / info leakage | Yes — generic errors, no stack traces | §10 |
| Input validation and size limits | Yes — upload cap, page-size cap, schema validation | tests §15 |
| Audit trail | Yes — and a silent-failure bug found and fixed | §11 |
| Immutable records | Yes — enforced in four places | §8 |
| Regulatory compliance (CDSCO GDP) | Traceable actor and timestamp on every action | §8, §11 |
| PII handling | No patient data stored at all | §13 |
| Dependency vulnerabilities | Yes — audited, four packages upgraded | §12 |
| Security testing | Yes — 155 adversarial tests | §15 |
| Webhook replay | **Not applicable** — no webhooks exist | §13 |
| Insecure CI/CD | **Not applicable yet** — no pipeline exists | §13 |
| Race conditions | **Not proven** — stated honestly | §13 |
| Penetration test | **Not done** | §13 |

---

## 15. Running the tests

```bash
python backend/sectest.py      # 155 adversarial tests, exits non-zero on failure
python backend/selftest.py     # 90 application checks, incl. precision/recall
python -m pip_audit -r requirements.txt
```

`sectest.py` starts its own server on a spare port against a throwaway database,
so it never touches real data. Each phase presents its own source address, so one
phase's rate-limit budget cannot silently exhaust the next one's — a harness bug
that, uncaught, would have made the brute-force test pass for the wrong reason.

| Phase | Tests |
|---|---|
| 1. Unauthenticated access | 12 |
| 2–3. CSRF and cookie flags | 9 |
| 4. Response headers | 13 |
| 5–6. Enumeration and timing | 4 |
| 7. Brute force | 7 |
| 8. Session tokens | 7 |
| 9. Multi-tenancy | 6 |
| 10–11. Injection and XSS | 7 |
| 12. Open redirect | 6 |
| 13–14. OIDC verification, state, PKCE | 23 |
| 15–17. Limits, ledger, secrets | 20 |
| 18. Authorisation coverage | 2 |
| 19. Google sign-in end to end | 39 |

### Enabling Google sign-in

Not required to run the application. To turn it on:

1. Google Cloud Console → APIs & Services → Credentials → **OAuth client ID**,
   type *Web application*.
2. Authorised redirect URI: `http://127.0.0.1:8000/api/auth/google/callback`
   (or your deployed origin plus that path — it must match exactly).
3. Set the environment variables, then restart:

```
GOOGLE_CLIENT_ID=<client id>.apps.googleusercontent.com
GOOGLE_CLIENT_SECRET=<client secret>
GOOGLE_REDIRECT_URI=http://127.0.0.1:8000/api/auth/google/callback
```

The sign-in page shows **Continue with Google** only when the server reports the
feature configured, so a missing credential degrades to password sign-in rather
than to a broken button.

For a public deployment also set `COOKIE_SECURE=true` and, behind a reverse
proxy, `TRUST_PROXY=true`.
