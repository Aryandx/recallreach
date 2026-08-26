# What changed, and why

For the team. Everything below is in the repository and running — the figures
are measured, not estimated, and each claim names the file or the test that
backs it. If you are updating the deck, §1 and §7 are the slide-ready parts.

**Where to start:** run `python backend/uitest.py` and watch a browser sign up,
sign in and mint an invite. That one command exercises most of what follows.

---

## 1. The headline

| | Before | Now |
|---|---|---|
| Frontend | 1,600 lines of hand-written HTML/CSS/JS in three files | React 18 + Vite, 40 components in `frontend/client/src` |
| Accounts | one, hard-coded at first run | self-service sign-up, invite codes, roles |
| Passwords | scrypt (already good) | scrypt + a policy, a live strength meter, and no timing leak |
| Sign-in options | email + password | email + password, or Google (OpenID Connect) |
| Database | SQLite on one laptop | SQLite **plus** a live MongoDB Atlas copy |
| Security tests | none | **176** adversarial tests, all passing |
| UI tests | none | **44** real-browser tests, all passing |
| Total automated checks | 90 | **367** |

```
python backend/selftest.py    90/90    application logic, precision & recall
python backend/sectest.py    176/176   attacks against a running server
python backend/authtest.py    57/57    the account lifecycle
python backend/uitest.py      44/44    a real browser driving the real UI
```

Screening accuracy is unchanged and re-verified after every one of these
changes: **precision 91.1%, recall 90.0%, F1 0.906, zero false positives in the
CONFIRMED band.**

---

## 2. The frontend: why React is actually better here

The mentor's point was right, and it is worth being precise about *why*, because
"HTML/CSS is old" is not the reason — plenty of excellent software is served as
plain HTML. The reasons that apply to this application are concrete:

**One source of truth for a piece of UI.** An alert row appears on the
dashboard, in the alerts list, and in the matched-batches view. In the old file
it was a template string duplicated and edited in three places, and they had
already drifted. Now it is `components/AlertRow.jsx`, imported three times.
Fixing the row fixes it everywhere, which is the difference between a demo and
something a team can keep working on.

**The UI cannot fall out of step with the data.** The old code re-rendered by
hand: change a number, remember to call the right redraw function, remember the
countdown, remember the sidebar badge. Every "the screen didn't update" bug came
from a forgotten call. React re-renders from state, so a stale screen is not a
category of bug that exists any more.

**State that several screens share lives in one place.** `auth/AuthContext.jsx`
holds the session; `hooks/usePharmacyData.jsx` holds the live pharmacy data and
the server-sent-events stream. Previously these were globals mutated from
wherever, which is why a sign-out sometimes left the old pharmacy name on
screen.

**A build step that catches mistakes.** A typo in a component name fails the
build. In the old bundle it failed silently at runtime, in whichever browser the
demo happened to be running in.

**It is still one static file.** This matters for this project specifically:
`npm run build` compiles to exactly `frontend/index.html`, `app.js` and
`theme.css` — the three files `backend/main.py` already served. **The backend
did not change to accommodate the frontend**, the `.exe` still has no Node
inside it, and the app still runs offline on a pharmacy counter.

```
frontend/client/src/          the source you edit
        ├── api.js            the one door to the backend
        ├── auth/             session, sign-in, sign-up
        ├── hooks/            live data + SSE
        ├── components/       shared pieces
        └── pages/            one file per screen
                ↓  npm run build
frontend/{index.html, app.js, theme.css}   ← what the server serves
```

**Working on it:** `cd frontend/client && npm run dev` gives hot reload on
:5173 and proxies the API to :8000. Run `npm run build` before committing —
`uitest.py` drives the compiled output, so it fails if you forget.

### What had to be fixed to make it work

The React app in the zip was written against an **older version of our
backend**. Dropped in as-is it could not sign in at all: it sent no CSRF token,
so every POST came back `403`. Three integration fixes:

1. `api.js` now sends `X-CSRF-Token` on every write.
2. A `401` from the sign-in route is a wrong password, not an expired session —
   swallowing that message is what makes a button look broken.
3. A `429` surfaces the wait, so a locked-out user reads "try again in 15
   minutes" instead of clicking eight more times.

It also had no UI for features the backend already had. Sign-up, invite codes,
session management and the cloud panel were built and wired in.

### Typography

The zip used system font stacks, which means the same build looks like a
different product on a Mac, a demo laptop and a projector. Three bundled faces
now, each with one job: **IBM Plex Sans** for the interface (drawn for
engineering documentation), **Newsreader** for headings (a news serif — the
right register for a recall notice), **IBM Plex Mono** for every batch code and
quantity. 292 KB, served from `/fonts` by our own backend, so it works offline
and no third party learns who is using the app.

---

## 3. Authentication

Three tables carry it, and the split between them is the design:

```
   app_user                pharmacy_user                pharmacy
 ┌───────────────┐      ┌──────────────────┐      ┌──────────────────┐
 │ id            │◄─────┤ user_id          │      │ id               │
 │ email         │      │ pharmacy_id      ├─────►│ name, city       │
 │ password_hash │      │ role             │      │ licence_no       │
 │ external_id   │      └──────────────────┘      └──────────────────┘
 └───────┬───────┘        WHO MAY TOUCH WHAT
         │                    session
         └───────────────►┌────────────────────┐
                          │ token_hash  (PK)   │
                          │ user_id, expires   │
                          └────────────────────┘
```

Nobody is "an owner" — they are *an owner of pharmacy 2*. **A login proves
identity; it does not grant access.** Access is decided per request by looking
up `pharmacy_user`, and the pharmacy id in the URL is never trusted:

> A path parameter is a request from the client, not a fact.

An unauthorised read returns **404, not 403** — a 403 would confirm the pharmacy
exists, which is itself a disclosure.

### Sign-up, two honest routes

- **Open a new pharmacy** → you become its owner.
- **Join one with an invite code** → the code decides which pharmacy and which
  role.

There is deliberately **no "choose your pharmacy" dropdown**. That would hand
the tenant boundary away at the front door.

Invite codes are bearer credentials, so they are treated like session tokens:
random, stored only as a SHA-256 digest, single-use, expiring in 7 days. The
owner sees the code once. Single-use is enforced by the *database*, not by
Python:

```sql
UPDATE invite SET used_at = ?, used_by = ?
WHERE code_hash = ? AND used_at IS NULL
```

That `AND used_at IS NULL` is what makes two simultaneous sign-ups with one code
impossible. A check-then-write in Python has a gap another request can slip
through.

### Password policy

Length-led. There is no "must contain a capital and a symbol" rule, because that
rule reliably produces `Password1!` and a sticky note on the monitor. What is
checked is what actually goes wrong: under 10 characters, breach-list entries,
too few distinct characters, and passwords containing the user's own name or
email. The strength meter calls the same server function that refuses you, so
the bar and the rule can never disagree.

### Google sign-in (OpenID Connect)

Written out in `backend/oauth.py` rather than pulled from a library, so every
required check is visible and individually tested: single-use **state**, **PKCE**
S256, **nonce** binding, **RS256-only** verification (rejecting `alg=none` and
HMAC confusion), issuer/audience/expiry, `email_verified`, and subject-first
account linking. **39 tests** drive the real routes against a locally minted
identity provider.

It is off until `GOOGLE_CLIENT_ID` is set — see `AUTHENTICATION.md` §7 for the
four console steps.

### Recovering an account

There is no "forgot password" email in a locally-run app, so recovery lives
outside the browser:

```bash
python backend/account.py list                      # who exists, who is locked
python backend/account.py password you@pharmacy.in  # set a new one
python backend/account.py unlock   you@pharmacy.in  # clear a lockout
```

A password reset revokes every existing session — otherwise whoever prompted the
reset keeps their access.

---

## 4. The database

### Local: SQLite

One file, `data/nsqguard.db`. No server, no cloud account, no network call.
Schema changes are **recorded migrations** (`backend/migrations.py`, now at
**v7**), each running once, in order, and individually idempotent — so an
existing install upgrades cleanly instead of silently missing a column.

Recent migrations: audit trail + OAuth flow store (v5), invite codes (v6),
durable lockout state (v7).

### Cloud: MongoDB Atlas

Every account, session, audit line, imported CSV row, alert and ledger decision
is written through to Atlas as it happens. Measured: **a new account appears in
Atlas 1 second after sign-up; a 1,960-row CSV import lands in 1 second.**

Two rules `backend/mongo.py` never breaks:

1. **It cannot take the application down.** Every write is best-effort on a
   background thread behind a short timeout. If Atlas is unreachable the
   pharmacy keeps working on local storage and a status flag turns red. A
   dropped mirror write is an inconvenience; a blocked "stop selling this batch"
   is a safety problem.
2. **It never widens what is stored.** The same scrypt hashes and SHA-256
   digests go to Atlas that are held locally. No plaintext password, no live
   session token, no usable invite code. If that cluster leaked tomorrow it
   would hand over no credential.

It is a real store, not a screenshot: `python backend/mongo.py restore` rebuilds
a working local database from it.

```bash
python backend/mongo.py status   # connection + per-collection counts
python backend/mongo.py sync     # push everything now
```

Also visible in the app under **Settings → Cloud copy**.

> **Rotate the Atlas password.** The current one was pasted into a chat window,
> which means it should be treated as public. Atlas → Database Access → Edit →
> Edit Password, then update `MONGODB_URI` in `.env`.

---

## 5. Cybersecurity

Full detail in **`SECURITY.md`**, including an explicit section on what is *not*
done. Summary:

| Control | Implementation |
|---|---|
| Passwords | scrypt, n=2¹⁴, per-password salt, `compare_digest` |
| Sessions | 256-bit tokens stored **only** as SHA-256 digests; HttpOnly, SameSite=Lax; server-side logout |
| CSRF | SameSite + double-submit token on **every** write, enforced by an AST check |
| Rate limiting | per-address sliding window + per-account lockout, persisted in the DB |
| Authorisation | session-derived, never from the URL; an AST test fails the build if a route skips it |
| Multi-tenancy | 404 not 403, plus Postgres row-level security |
| Injection | bound parameters throughout; tested with six payloads |
| XSS | React escapes by construction; `dangerouslySetInnerHTML` appears nowhere, and a test enforces that |
| Headers | 9 on every response — CSP with no `unsafe-inline`, no external origin at all |
| Secrets | environment only; source is scanned for leaked keys |
| Audit trail | every authentication event; never a password or token |
| Ledger | append-only, enforced in four independent places |
| Dependencies | `pip-audit` clean; four packages upgraded off published advisories |

### Six real bugs the testing found

Worth naming, because "we wrote tests" means nothing without them:

1. **A timing leak.** A Google-only account returned in **5 ms** against
   160–340 ms for every other path — you could identify those accounts from the
   outside with a stopwatch. Every attempt now runs exactly one scrypt
   verification: **76 ms vs 79 ms, a 4% spread.**
2. **The audit trail was silently discarding everything.** `ensure_audit_table()`
   was defined and never called, and `audit()` swallowed its own exceptions. Now
   a recorded migration, and a failing write warns.
3. **A 401 swallowed the server's message**, so a wrong password showed "sign in
   required". A user clicked eight times in two seconds and locked their own
   account — visible in the audit trail.
4. **The create-account card was clipped** at top −125px with no scroll, putting
   the error message below the fold. A rejected sign-up looked like a dead
   button.
5. **Logout deleted the CSRF cookie**, so signing back in was impossible in a
   single-page app. It now rotates the token instead.
6. **Binary uploads were accepted** — the CSV parser's `latin-1` fallback
   decodes anything, so a `.exe` parsed into nonsense rows and returned 200.

### Not done — say this if a judge asks

No MFA (the largest remaining gap), no self-service password reset, in-memory
rate limiting that would be wrong behind a load balancer, unproven write-race
safety, and no independent penetration test. **No patient data is stored
anywhere in the system** — the register holds product, batch, quantity and
supplier, which is commercial data, not health data.

---

## 6. Files worth reading

| File | What it covers |
|---|---|
| `SECURITY.md` | every control, how it was verified, and what is not covered |
| `AUTHENTICATION.md` | how auth works end to end, with the DB diagrams |
| `frontend/client/README.md` | the React layout and the two things that catch people out |
| `docs/SETUP_AND_CREDENTIALS.md` | every credential, and the Google setup steps |
| `backend/sectest.py` | the attacks, readable as a list of what we defend against |

---

## 7. Slide-ready lines

- Frontend rebuilt in **React 18 + Vite** — 40 components, compiles to three
  static files, backend unchanged, still runs offline.
- **367 automated checks** across four suites: application logic, security,
  account lifecycle, and a real browser.
- **176 adversarial security tests** — SQL injection, stored XSS, CSRF forgery,
  session forgery, cross-tenant access, `alg=none` and HMAC JWT confusion, OAuth
  state replay, open redirects.
- Authentication with **scrypt**, hashed sessions, per-account lockout, full
  audit trail, and **Google OpenID Connect** with PKCE.
- **Dual persistence** — SQLite locally, MongoDB Atlas live-mirrored, with the
  cloud copy provably carrying no usable credential.
- Screening accuracy held at **91.1% precision / 90.0% recall** through every
  one of these changes.
- **Six real defects found and fixed by our own tests**, including a measurable
  timing side-channel in the login.
