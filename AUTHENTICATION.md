# How authentication works

Everything below is running right now on `http://127.0.0.1:8000`, storing to a
local SQLite file, and verified by `backend/authtest.py` (57 checks) and
`backend/sectest.py` (165 checks).

---

## 0. Why it looked like there was no authentication

You were right that something was missing, but it was three different things,
and only one of them was a genuine hole.

| What you saw | What was actually true |
|---|---|
| "It never asks me to log in" | It had asked you, once, days ago. A session lasts 14 days, so your browser walked straight in. There were **19 live sessions** in the database. That is authentication working, and it is also why it was invisible. |
| "There is no sign up" | **Correct, and this was the real gap.** Exactly one account existed — `pharmacist@example.com`, created by the bootstrap on first run. There was no way to make a second one from the interface. |
| "There is no Google auth" | The code was complete and tested, but the button only draws when `GOOGLE_CLIENT_ID` is set. It was not set, so the button was never rendered. |

All nineteen stale sessions have been cleared, so the sign-in screen appears
now. The sign-up gap is closed. Google is explained in §7 — it needs one thing
from you that I cannot create on your behalf.

---

## 1. The mental model

Three tables carry the whole system, and the relationship between them is the
design:

```
   app_user                pharmacy_user                  pharmacy
 ┌───────────────┐      ┌──────────────────┐      ┌────────────────────┐
 │ id            │◄─────┤ user_id          │      │ id                 │
 │ email         │      │ pharmacy_id      ├─────►│ name               │
 │ password_hash │      │ role             │      │ city, licence_no   │
 │ name          │      │ created_at       │      └────────────────────┘
 │ external_id   │      └──────────────────┘
 │ disabled      │        WHO MAY TOUCH WHAT
 └───────┬───────┘
         │                    session
         │              ┌────────────────────┐
         └─────────────►│ token_hash  (PK)   │
                        │ user_id            │
                        │ created_at         │
                        │ expires_at         │
                        └────────────────────┘
```

- **`app_user`** — who someone is. One row per person.
- **`pharmacy_user`** — what they may touch. A person is not "an owner"; they are
  *an owner of pharmacy 2*. This is the entire tenant boundary.
- **`session`** — proof they are currently signed in, on one device.

The important consequence: **a login proves identity, it does not grant access.**
Access is decided separately, per request, by looking up `pharmacy_user`.

---

## 2. Signing up

Two routes, because there are exactly two honest ways a new account can come
into existence.

### Opening a new pharmacy — `POST /api/auth/signup`

```
Browser                          Server                        SQLite
   │                               │                             │
   │ email, password, name,        │                             │
   │ pharmacy name, city ─────────►│                             │
   │                               │ validate email shape        │
   │                               │ validate password policy    │
   │                               │ is the email taken? ───────►│
   │                               │◄─── no                      │
   │                               │                             │
   │                               │ INSERT pharmacy ───────────►│  id = 2
   │                               │ scrypt(password) ~80ms      │
   │                               │ INSERT app_user ───────────►│  id = 5
   │                               │ INSERT pharmacy_user ──────►│  5 → 2, owner
   │                               │ issue session ─────────────►│  sha256(token)
   │◄── Set-Cookie + your profile ─┤                             │
```

The person who signs up becomes the **owner** of the pharmacy they just created.
They see an empty workspace until they import a register.

### Joining an existing pharmacy — `POST /api/auth/signup/invite`

The owner generates a code in **Team & access** and hands it over. The code —
not the person signing up — decides which pharmacy and which role.

**What is deliberately not offered: a "choose your pharmacy" dropdown.** That
would let anyone pick someone else's shop out of a list, which gives away the
entire tenant boundary at the front door. A new account lands either in a
pharmacy it just created, or in one an owner explicitly invited it to.

### The password policy, and why it is shaped this way

```python
if len(password) < 10:                     "at least 10 characters"
if password.lower() in _COMMON:            "appears in every breach list"
if len(set(password)) < 5:                 "repeats too few distinct characters"
if your_email_local_part in password:      "must not contain your email"
if your_name in password:                  "must not contain your name"
```

There is no "must contain a capital and a symbol" rule. That rule reliably
produces `Password1!` and a sticky note on the monitor. Length does the real
work, so length is what is enforced, along with the failures that actually
happen: the shop's own name, the user's own email, and the handful of strings
that top every breach corpus.

The strength meter calls `POST /api/auth/password-check`, so the bar you see and
the rule that refuses you are **the same code**. A meter that disagrees with the
server is worse than no meter.

---

## 3. Signing in

```
POST /api/auth/login   { email, password }
```

1. **Is this account locked?** Eight failures locks it for 15 minutes.
2. **Is this address over its rate limit?** Eight attempts per 5 minutes.
3. **Verify the password.** Exactly one scrypt verification runs, always —
   see §6 on why "always" matters.
4. On success: write a session row, set two cookies, audit the event.
5. On failure: `email or password is incorrect`. Never which half was wrong.

### What the cookies are

| Cookie | HttpOnly | What it is |
|---|---|---|
| `nsqg_session` | **yes** | The session token. Script cannot read it, so an XSS bug cannot steal the account. |
| `nsqg_csrf` | no | A CSRF token the page must echo back in a header. Readable **by design** — that is how double-submit works. It carries no authority alone. |

---

## 4. How the database stores it

### The password is never stored

```
scrypt$16384$8$1$uWyV5xL2...$9f3aK1p...
  │      │   │ │      │           └── the derived key, base64
  │      │   │ │      └── a fresh 16-byte random salt, base64
  │      │   │ └── p, parallelisation
  │      │   └── r, block size
  │      └── n = 2^14, the work factor
  └── the algorithm
```

The parameters travel *with* the hash, so `n` can be raised later without
invalidating anyone's existing password. Verification is `hmac.compare_digest`,
not `==`, because a byte-by-byte comparison leaks the hash one byte at a time to
anyone who can measure the timing.

You can confirm nothing is stored in the clear:

```bash
python -c "import sys; sys.path.insert(0,'backend'); from db import db; \
print(db.rows('SELECT email, password_hash FROM app_user'))"
```

### The session token is never stored either

The browser holds a 32-byte random token. The database holds **only its
SHA-256 digest**. Nothing anywhere can reverse it.

```
browser cookie:  aB3xK9...            (256 bits from the OS CSPRNG)
database row:    sha256(aB3xK9...)    (a one-way digest)
```

So a stolen database copy yields **no usable sessions**. This is the same reason
passwords are hashed, applied to the thing that is actually presented on every
request.

### The invite code, same treatment

An invite code is a bearer credential — whoever holds it can join your shop — so
it gets the same handling. Only `sha256(code)` is stored. The owner sees the
plain code once, at the moment they create it, and there is no way to read it
back. Single-use, expires in 7 days.

The "single-use" part is enforced by the **database**, not by Python:

```sql
UPDATE invite SET used_at = ?, used_by = ?
WHERE code_hash = ? AND used_at IS NULL
```

That `AND used_at IS NULL` is what makes two simultaneous sign-ups with the same
code impossible. A check-then-write in Python has a gap between the check and
the write that a second request can slip through; putting the condition in the
`WHERE` clause lets the database decide the winner. The loser's half-made
account is deleted rather than left orphaned in no pharmacy.

---

## 5. What happens on every single request afterwards

This is the part that matters most, and it is six lines:

```python
def current_principal(request, authorization=None) -> Principal:
    p = auth.resolve(request.cookies.get(SESSION_COOKIE), bearer)
    if not p:
        raise HTTPException(401, "sign in required")
    return p

def require_member(pharmacy_id: int, principal = Depends(current_principal)) -> int:
    if not principal.can_read(pharmacy_id):
        raise HTTPException(404, ...)     # 404, not 403 — see below
    return pharmacy_id
```

```
GET /api/pharmacy/7/inventory
        │
        ├─ cookie → sha256 → SELECT session WHERE token_hash = ?
        │     ├─ no row?     401
        │     ├─ expired?    delete it, 401
        │     └─ disabled?   401
        │
        ├─ SELECT pharmacy_id, role FROM pharmacy_user WHERE user_id = ?
        │       → {2: "owner"}
        │
        └─ is 7 in {2}?  →  NO  →  404
```

Two things worth pausing on:

**The pharmacy id in the URL is never trusted.** It is compared against
memberships derived from the session. A path parameter is a request from the
client, not a fact.

**It returns 404, not 403.** A 403 would confirm that pharmacy 7 exists. Telling
an outsider which shops are registered is itself a disclosure, so an unauthorised
read is indistinguishable from a shop that does not exist.

`require_member` and `require_writer` are the *only* ways to obtain a pharmacy id
inside a route, so a new route physically cannot forget the check. And
`sectest.py` parses `main.py` with `ast` and **fails the build** if any route
outside a small, explicitly-probed public list takes no principal.

---

## 6. The timing detail that is easy to get wrong

An earlier version of the login returned in **5 ms** for an account that had no
password (a Google-only account) against **160–340 ms** for everything else.
The message was identical, but the clock gave it away — you could identify
Google-only accounts from the outside just by timing the response.

The fix is that *every* attempt runs exactly one scrypt verification, against a
dummy hash when there is no real one:

```python
stored = user["password_hash"] if (user and user.get("password_hash")) else _DUMMY_HASH
ok = verify_password(password, stored)
if not user or not user.get("password_hash") or not ok:
    raise ValueError("email or password is incorrect")
```

Measured after the fix: **76 ms unknown vs 79 ms known — a 4% spread.** The test
suite fails if that gap ever exceeds 50%.

---

## 7. Google sign-in

The code is complete and 39 tests drive the real routes end to end. It needs one
thing I cannot produce for you: **a Google OAuth client ID.** It is tied to your
own Google account and requires signing in to the Cloud Console, so this is the
one step that has to be yours.

### Four steps, about two minutes

1. Open <https://console.cloud.google.com/apis/credentials>
2. **Create credentials → OAuth client ID → Web application**
3. Under *Authorised redirect URIs* add **exactly** this line:
   ```
   http://127.0.0.1:8000/api/auth/google/callback
   ```
4. Run `python setup_google.py`, paste the client id and secret, and it writes
   `.env` and tells you to restart.

The button then appears on both the sign-in and create-account panes. Until
then it simply is not drawn — a missing credential degrades to password sign-in
rather than to a button that fails when clicked.

### What the flow does, in order

```
  Browser              RecallReach                    Google
     │  click ────────────►│                            │
     │                     │ generate state (random)    │
     │                     │ generate nonce (random)    │
     │                     │ generate PKCE verifier     │
     │                     │ store all three server-side│
     │◄── 302 with state, nonce, S256 challenge ───────►│
     │                                        consent screen
     │◄────────── 302 back with ?code=…&state=… ────────┤
     │  ──────────────────►│                            │
     │                     │ look up state, DELETE it   │  ← single use
     │                     │ exchange code + verifier ─►│
     │                     │◄────────── id_token ───────┤
     │                     │ verify signature (RS256)   │
     │                     │ verify iss / aud / exp     │
     │                     │ verify nonce matches       │
     │                     │ require email_verified     │
     │                     │ link by google:{sub}       │
     │◄── session cookie ──┤                            │
```

Each check blocks a specific attack:

| Check | Without it |
|---|---|
| `state`, single-use | An attacker can make your browser finish *their* login, so your work lands in their account |
| PKCE verifier | An intercepted authorization code is enough to sign in as you |
| `nonce` | A token minted for a different login can be replayed here |
| RS256 only | `alg=none`, or HMAC using the public key as the secret — the two classic JWT bypasses |
| `iss` / `aud` / `exp` | A token for someone else's app, or an expired one, is accepted |
| `email_verified` | An attacker claims an address Google never verified |
| link by `sub`, not email | Inside a Workspace, a reassigned address inherits the old owner's account |

A Google-created account has **no password hash at all**, and the password check
refuses an empty hash explicitly. It can only ever sign in through Google.

---

## 8. What you can click, right now

The server is running and the database is clean — one bootstrap account, one
pharmacy.

1. **Create account → Open a new pharmacy.** Watch the strength meter refuse a
   weak password. You become the owner of a brand-new, empty workspace.
2. **Team & access** in the sidebar. Your live sessions are listed — that is the
   `session` table, rendered. Sign out of all of them and you are ejected
   immediately, because the row is gone, not just the cookie.
3. **Generate an invite code.** Copy it, open a private window, and join with it.
   Try it a second time: refused.
4. Try reading the other pharmacy: `http://127.0.0.1:8000/api/pharmacy/1/inventory`
   while signed into your own. **404.**

The old demo login still works: `pharmacist@example.com` / `pharmacist123`.

---

## 9. Where the data actually is

```
C:\Users\aryxn\Projects\sih-nsq\nsqguard\data\nsqguard.db
```

One SQLite file. No server, no cloud account, no network call — which is exactly
what "store this in a local database" should mean. The `.exe` build relocates it
beside the executable via `RECALLREACH_DATA`, so a teammate's copy carries its
own database.

Inspect it any time:

```bash
python -c "import sys; sys.path.insert(0,'backend'); from db import db; \
[print(r) for r in db.rows('SELECT id,email,name,external_id FROM app_user')]"
```

Moving to Postgres or Supabase changes one environment variable
(`DATABASE_URL`); every query above is written against a single interface that
serves both, and `docs/supabase_rls.sql` adds row-level security as a second,
independent tenant barrier.

---

## 10. Tests

```bash
python backend/authtest.py    # 57 checks — the account lifecycle
python backend/sectest.py     # 165 checks — attacks on all of it
```

`authtest.py` runs the real routes against a throwaway database: open a
pharmacy, sign out, sign back in, invite a colleague, have them join, then prove
the two shops cannot see each other. It also drives the failures — weak
passwords, reused codes, duplicate emails, a pharmacist trying to invite, an
owner reaching into someone else's shop.

Sample of what it asserts:

```
[1] opening a new pharmacy
  PASS  the password is stored as a scrypt hash, never in the clear
  PASS  membership links the two
[5] inviting a colleague
  PASS  only a hash of the code is stored
  PASS  the invite list never returns a usable code
[7] the code cannot be used twice
  PASS  a used code is refused
  PASS  the refused sign-up created no account
[9] two pharmacies cannot see each other
  PASS  the second owner cannot read the first's inventory
[10] sessions are visible and revocable
  PASS  revoking clears every session for that account   [1 -> 0]
[11] the audit trail recorded it
  PASS  no password appears in the audit trail
  PASS  no invite code appears in the audit trail
```

`SECURITY.md` covers the rest: CSRF, rate limiting, headers, injection, and an
explicit section on what is **not** done — no MFA, no password reset, in-memory
rate limiting that would be wrong behind a load balancer. Read that section
before a mentor asks.
