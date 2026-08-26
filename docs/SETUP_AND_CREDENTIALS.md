# NSQ.GUARD — Setup, links and credentials

Everything you need to type, and every page you need to open, in order.

**The short version:** the application runs with **no credentials at all**. Cloud
accounts are optional and only needed when you want several pharmacies sharing
one database, or real email leaving the machine.

---

## 0. Run it right now (no accounts, no keys, 2 minutes)

```bash
cd C:\Users\aryxn\Projects\sih-nsq\nsqguard
pip install -r requirements.txt
run.bat
```

The first run fetches the live CDSCO feed (about 7 seconds), builds a demo
pharmacy, and opens <http://127.0.0.1:8000>.

What you get without any credentials:

| Capability | Works? | How |
|---|---|---|
| Live CDSCO data | Yes | Public API, no key exists to obtain |
| Batch matching + alerts | Yes | Runs locally |
| Compliance ledger + printable register | Yes | Local database |
| Precision/recall measurement | Yes | `/#accuracy` |
| Alert emails | Yes, to disk | Written to `data/outbox/*.html` |
| Sign-in, roles, tenant isolation | Yes | Local accounts, scrypt-hashed |
| CSV import from billing software | Yes | Drag a file onto Import stock |
| Automatic refresh every 4 hours | Yes | Runs inside the app |
| Live updates in the browser | Yes | Server-Sent Events |
| Multi-pharmacy on shared Postgres | No | Needs Supabase |
| Real email delivery | No | Needs AWS SES |
| Scheduled unattended runs | No | Needs n8n |

---

## 1. CDSCO — the data source

**No credentials. No registration. No API key.** This is public government data.

| What | Link |
|---|---|
| Public NSQ portal (human view) | <https://cdscoonline.gov.in/CDSCO/viewPublicNSQDrug> |
| Spurious drug portal | <https://cdscoonline.gov.in/CDSCO/viewPublicSpuriousDrugData> |
| CDSCO main site | <https://cdsco.gov.in/> |
| NSQ alert notifications | <https://cdsco.gov.in/opencms/opencms/en/Notifications/nsq-drugs/> |

The endpoints the application calls, verified live on 22 Aug 2026:

```
GET https://cdscoonline.gov.in/CDSCO/reportingYears?tab=nsq
    -> ["2019","2020",...,"2026"]

GET https://cdscoonline.gov.in/CDSCO/publicReportingMonths?year=2026&tab=nsq
    -> ["Jan","Feb",...,"Jul"]        <- bare month names, not "Jan-2026"

GET https://cdscoonline.gov.in/CDSCO/filteredNsqDrugTable?month=Jan-2026&source=&tab=nsq
    -> {"iTotalRecords":218,"aaData":[ ...records... ]}

GET https://cdscoonline.gov.in/CDSCO/filteredSpuriousDrugTable?month=Jan-2026&source=&tab=spurious
```

Two things worth knowing before you rely on it:

- The month list is **bare names**; the table endpoint wants `Mon-YYYY`. The
  client builds that string itself (`backend/cdsco.py`).
- Requests need a browser-like `User-Agent` and `X-Requested-With` header, or
  the portal returns its HTML shell instead of JSON.

---

## 2. Supabase — optional, for multi-pharmacy

Only needed when more than one pharmacy shares an installation and each must be
prevented from seeing the others' stock.

### Sign-up and links

| Step | Link |
|---|---|
| Create account | <https://supabase.com/dashboard/sign-up> |
| New project | <https://supabase.com/dashboard/new> |
| SQL editor (run the migration) | Dashboard → SQL Editor → New query |
| Connection string | Dashboard → Project Settings → Database → Connection string → **URI** |
| Free-tier limits | <https://supabase.com/pricing> |
| Row-level security docs | <https://supabase.com/docs/guides/database/postgres/row-level-security> |

### What to copy

From **Project Settings → Database → Connection string → URI**, choose the
**Session pooler** string (works without IPv6):

```
postgresql://postgres.abcdefghijklm:YOUR-PASSWORD@aws-0-ap-south-1.pooler.supabase.com:5432/postgres
```

Put it in `.env`:

```bash
DATABASE_URL=postgresql://postgres.abcdefghijklm:YOUR-PASSWORD@aws-0-ap-south-1.pooler.supabase.com:5432/postgres
```

Pick region **ap-south-1 (Mumbai)** so the data stays in India.

Then:

```bash
python backend/sync.py     # creates the tables and loads the feed
python backend/seed.py     # optional demo shelf
```

The application creates its own schema on startup — you do not need to paste SQL
for the tables. The SQL you *do* need is the row-level security policy, in
`docs/supabase_rls.sql`.

### Using Supabase Auth as well

Setting `DATABASE_URL` alone gives you shared Postgres; sign-in still uses local
accounts. To let Supabase issue identities too, add its JWT secret:

| Where | Value |
|---|---|
| Dashboard → Project Settings → API → JWT Settings → JWT Secret | `SUPABASE_JWT_SECRET` |
| Dashboard → Project Settings → API → Project URL | `SUPABASE_URL` |

```bash
SUPABASE_URL=https://abcdefghijklm.supabase.co
SUPABASE_JWT_SECRET=your-jwt-secret-from-the-dashboard
```

An API client then sends the Supabase access token as a normal bearer header:

```
Authorization: Bearer <supabase access_token>
```

The token is verified locally with the project secret — HS256, no network call
per request. Which pharmacy that person works at still comes from our
`pharmacy_user` table, because that is domain knowledge Supabase does not have.
Link a Supabase user after their first sign-in:

```sql
insert into pharmacy_user (user_id, pharmacy_id, role)
values ('<uuid from auth.users>', 1, 'pharmacist');
```

Roles are `owner`, `pharmacist` and `inspector`. Inspector is read-only.

### Enforcing separation in the database

Run `docs/supabase_rls.sql` in the SQL editor after the tables exist. It turns on
row-level security so one pharmacy cannot read another's stock even if an API
route forgets a `WHERE` clause, and it makes the compliance ledger append-only
with a trigger that blocks `UPDATE` and `DELETE` — including for the service role.

### Free tier reality

500 MB database. The full national feed is about 6 MB, and a 500-line pharmacy
adds well under 1 MB. You would need roughly 400 pharmacies before the free tier
runs out.

---

## 3. AWS SES — optional, for real email

**SES is billed per message sent, never per hour.** There is no idle cost. If
you send nothing, you pay nothing.

| Step | Link |
|---|---|
| Create AWS account | <https://portal.aws.amazon.com/billing/signup> |
| SES console (Mumbai region) | <https://ap-south-1.console.aws.amazon.com/ses/home?region=ap-south-1> |
| Verify a sender identity | SES → Identities → Create identity |
| Request production access | SES → Account dashboard → Request production access |
| SMTP / SES credentials | SES → SMTP settings → Create SMTP credentials |
| IAM console (for an access key) | <https://console.aws.amazon.com/iam/home#/users> |
| Pricing | <https://aws.amazon.com/ses/pricing/> |

### Costs, stated plainly

- **$0.10 per 1,000 emails** (about ₹9 per 1,000).
- New accounts get **3,000 message-charges free per month for the first 12
  months** under the current free tier.
- A 50-pharmacy pilot sending roughly 100 alert emails a day is ~3,000 a month —
  inside the free allowance, and about **₹27/month** after it ends.

### The step everyone gets stuck on

Every new SES account starts in a **sandbox**. In the sandbox you can only send
*to* addresses you have verified. Your alerts will silently fail to reach a real
pharmacist until you either:

1. verify the recipient address too (fine for a demo), or
2. request production access (takes a few hours to a day).

The mailer detects this specific failure and says so explicitly rather than
reporting a generic error — see `backend/mailer.py`.

### What to put in `.env`

Create an IAM user with the `AmazonSESFullAccess` policy, generate an access
key, then:

```bash
AWS_ACCESS_KEY_ID=AKIAIOSFODNN7EXAMPLE
AWS_SECRET_ACCESS_KEY=wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY
AWS_REGION=ap-south-1
SES_SENDER=alerts@yourdomain.in        # must be a verified identity
```

Restart, then check the health endpoint — `email_mode` should read `ses`:

```bash
curl http://127.0.0.1:8000/api/health
```

---

## 4. n8n — optional, for unattended scheduling

Without n8n you press **Run sync** in the app. With it, the check happens at
00:15 UTC every day whether anyone opens the app or not.

| Step | Link |
|---|---|
| n8n Cloud (free tier) | <https://app.n8n.cloud/register> |
| Self-host with Docker | <https://docs.n8n.io/hosting/installation/docker/> |
| Schedule trigger docs | <https://docs.n8n.io/integrations/builtin/core-nodes/n8n-nodes-base.scheduletrigger/> |
| Import a workflow | n8n → Workflows → ⋯ → Import from File |

### Import and configure

1. Import `n8n/nsqguard_daily_sync.json`.
2. Set two environment variables in n8n (Settings → Variables, or your Docker
   env):

```
NSQGUARD_URL   = http://host.docker.internal:8000     # or your public URL
NSQGUARD_TOKEN = whatever you set as API_TOKEN in .env
```

3. Activate the workflow.

`host.docker.internal` is how a container reaches an application running on the
host machine. If n8n Cloud is calling a laptop, the laptop needs a public URL —
use a tunnel such as <https://ngrok.com/> for a pilot.

### Self-host in one command

```bash
docker run -d --name n8n -p 5678:5678 \
  -e GENERIC_TIMEZONE="Asia/Kolkata" \
  -e NSQGUARD_URL="http://host.docker.internal:8000" \
  -e NSQGUARD_TOKEN="your-token" \
  -v n8n_data:/home/node/.n8n \
  docker.n8n.io/n8nio/n8n
```

Then open <http://localhost:5678>.

### Why the workflow is only five nodes

An earlier design rebuilt fetching, cleaning and matching as a chain of n8n
nodes. That was a mistake: it duplicated logic that already exists in Python,
and it meant the scheduled path and the button path could drift apart. The
workflow now calls `POST /api/sync` and concerns itself with scheduling,
retries, and noticing when coverage drops — the things n8n is genuinely good at.

---

## 5. Appwrite — evaluated, not adopted

Appwrite was assessed alongside Supabase. It is a capable platform, and its
built-in messaging would have removed the need for SES.

It was not adopted because this problem is relational. Matching a shelf against
a national feed is a join with fuzzy comparison, ranked and grouped; expressing
that over a document API means pulling data into application memory to do work
Postgres does natively. Row-level security also maps directly onto "each
pharmacy sees only its own stock", which is the one security property that
matters here.

If you want to revisit it: <https://appwrite.io/docs/advanced/self-hosting>.

---

## 6. Complete `.env` reference

```bash
# All optional. Empty = SQLite, local accounts, outbox email.
DATABASE_URL=
SUPABASE_URL=
SUPABASE_JWT_SECRET=
AWS_ACCESS_KEY_ID=
AWS_SECRET_ACCESS_KEY=
AWS_REGION=ap-south-1
SES_SENDER=
SES_CONFIGURATION_SET=
REFRESH_HOURS=4
BOOTSTRAP_EMAIL=pharmacist@example.com
BOOTSTRAP_PASSWORD=pharmacist123
COOKIE_SECURE=false      # set true when served over HTTPS
API_TOKEN=
```

Verify what is actually active:

```bash
curl http://127.0.0.1:8000/api/health
# {"status":"ok","database":"sqlite","email_mode":"console","feed_records":6356,...}
```

`database` and `email_mode` tell you which path you are on. There is no way to
be confused about whether a credential took effect.

---

## 7. Cost summary

| Scenario | Monthly cost |
|---|---|
| Local demo, SQLite, outbox email | **₹0** |
| Supabase free + SES free tier + n8n Cloud free | **₹0** |
| 50 pharmacies, ~3,000 emails/month, after SES free year | **≈ ₹27** |
| Add a small VPS to self-host everything | ₹500 – ₹1,500 |

The dominant cost at any realistic pilot scale is the VPS, not the services.
SMS would change this — at roughly ₹0.12–0.25 per message, SMS costs more than
everything else combined, which is why alerts are email-first.

---

## 8. Troubleshooting

**`ModuleNotFoundError: rapidfuzz`** — `pip install -r requirements.txt`.

**Feed shows 0 records** — run `python backend/sync.py` and read the output. If
`months_failed` is non-empty, CDSCO was unreachable; the app keeps serving the
last stored feed and says when it was fetched.

**SSL errors talking to CDSCO** — expected. The portal's certificate chain is not
consistently trusted on Windows, so `backend/cdsco.py` sets `verify=False`. This
is public read-only government data with no credentials in the request.

**Alerts don't appear after adding stock** — stock is screened on insert, but
only if the feed is loaded. Check `/api/health` shows a non-zero `feed_records`.

**Email says `console` after setting AWS keys** — all three of
`AWS_ACCESS_KEY_ID`, `AWS_SECRET_ACCESS_KEY` and `SES_SENDER` must be present.
Missing any one falls back to the outbox.

**Signed out immediately after signing in** — the session cookie is rejected.
If you serve over HTTPS set `COOKIE_SECURE=true`; if over plain HTTP leave it
unset. A `secure` cookie is silently dropped on an insecure origin.

**CSV import says it cannot find a header row** — the file needs a column whose
name resembles a batch number and one that resembles a product name. The preview
lists the column names it did find. Anything above the header row (shop name,
date range) is ignored automatically.

**Live updates stop after a minute** — something between browser and app is
buffering. The stream already sends `X-Accel-Buffering: no` and a keepalive every
20 seconds; check any proxy in front of it.

**n8n can't reach the app** — from a container, `localhost` is the container. Use
`host.docker.internal`, or put both behind the same Docker network.

---

## Google sign-in (optional)

The application runs fully without this. Turn it on only if you want the
**Continue with Google** button; when the variables are absent the button is not
rendered at all, so a missing credential degrades to password sign-in rather
than to a broken button.

1. <https://console.cloud.google.com/apis/credentials> -> **Create credentials**
   -> **OAuth client ID** -> application type **Web application**.
2. Under *Authorised redirect URIs* add exactly:
   `http://127.0.0.1:8000/api/auth/google/callback`
   (for a deployed copy, your origin followed by that same path). Google
   compares this string character for character.
3. Copy the client id and secret into your `.env`:

```
GOOGLE_CLIENT_ID=<something>.apps.googleusercontent.com
GOOGLE_CLIENT_SECRET=<secret>
GOOGLE_REDIRECT_URI=http://127.0.0.1:8000/api/auth/google/callback
```

4. Restart. `GET /api/auth/config` should now report `"google": true`.

A person who signs in this way gets an account with **no password**, linked to
their Google subject id. An owner still has to grant them a pharmacy membership
before they can see anything.

## Hardening variables for a public deployment

| Variable | Set it to | Why |
|---|---|---|
| `COOKIE_SECURE` | `true` | Marks cookies `Secure` and enables HSTS. Leave unset for a local HTTP demo, or the browser will pin `127.0.0.1` to HTTPS and break your other local projects. |
| `TRUST_PROXY` | `true` | Only behind a reverse proxy. It makes the rate limiter read `X-Forwarded-For`; set it without a proxy and any client can bypass the limiter by spoofing that header. |
| `LOGIN_MAX_ATTEMPTS` | `8` (default) | Failures before an account locks. |
| `LOCKOUT_SECONDS` | `900` (default) | How long it stays locked. |
| `API_MAX_REQUESTS` / `API_WINDOW_SECONDS` | `300` / `60` (defaults) | Per-address API rate limit. |
| `RECALLREACH_NO_SCHEDULER` | `1` | Offline switch. Stops the four-hourly CDSCO fetch, for tests or a machine with no network. |

See `SECURITY.md` for what each control defends against and what is not covered.
