# RecallReach

**CDSCO Not-of-Standard-Quality batch monitoring for retail pharmacy.**

> ### 📋 New here, or updating the deck? Read **[WHATS_NEW.md](WHATS_NEW.md)** first.
>
> Everything that changed in the latest release, written for the team: the
> React frontend and why it is better than the old one, authentication, the
> database, and the security work — with slide-ready lines at the end.
>
> | Document | What it covers |
> |---|---|
> | **[WHATS_NEW.md](WHATS_NEW.md)** | what changed and why — **start here** |
> | [AUTHENTICATION.md](AUTHENTICATION.md) | how sign-in, sign-up and sessions work |
> | [SECURITY.md](SECURITY.md) | every security control, and what is *not* covered |
> | [frontend/client/README.md](frontend/client/README.md) | working on the React UI |


CDSCO tests medicine samples every month and publishes the ones that fail. The
list is public — but it is a list of **batches**, and a pharmacist holds
**stock**. Joining the two is manual work nobody has time to do every month, so
failed batches stay on shelves and get sold.

RecallReach turns the direction around. **Instead of a pharmacist searching the
list, the list watches the shelf** — automatically, every four hours.

<!-- badges -->
![self-tests](https://img.shields.io/badge/self--tests-90%2F90-brightgreen)
![precision](https://img.shields.io/badge/precision-91.1%25-brightgreen)
![recall](https://img.shields.io/badge/recall-90.0%25-brightgreen)
![false positives in Confirmed band](https://img.shields.io/badge/false%20positives%20in%20Confirmed-0-brightgreen)
![python](https://img.shields.io/badge/python-3.11%2B-blue)

---

## Frontend

The UI is React 18 + Vite, in `frontend/client`. It compiles to the three
static files the backend serves, so running the app needs no Node at all —
only changing the UI does.

```bash
cd frontend/client && npm install && npm run build
```

See `frontend/client/README.md` for the layout and for the two things that
catch people out (CSRF on every write, and bundled fonts under a strict CSP).

## Contents

- [Run it](#run-it)
- [What actually happens — the whole flow](#what-actually-happens--the-whole-flow)
- [Stage 1 — Ingest](#stage-1--ingest-the-cdsco-feed)
- [Stage 2 — Normalise](#stage-2--normalise-the-part-that-makes-it-work)
- [Stage 3 — Intake](#stage-3--intake-the-pharmacists-shelf)
- [Stage 4 — Match](#stage-4--match-three-signals-and-a-refusal-to-guess)
- [Stage 5 — Classify](#stage-5--classify-cdscos-own-recall-framework)
- [Stage 6 — Alert](#stage-6--alert-and-notify)
- [Stage 7 — Act & Ledger](#stage-7--act-and-the-compliance-ledger)
- [Measured accuracy](#measured-accuracy)
- [Architecture](#architecture)
- [API](#api)
- [Deployment](#deployment)
- [What this deliberately does not do](#what-this-deliberately-does-not-do)
- [Known limitations](#known-limitations)

---

## Run it

### Windows — no Python needed

Download `RecallReach.exe` from [Releases](../../releases), put it in a folder,
double-click. It fetches the CDSCO feed on first run (~10 s), opens your browser
at `http://127.0.0.1:8000`, and prints the sign-in credentials to its console.

```
Sign in with:  pharmacist@example.com  /  pharmacist123
```

### Any OS — from source

```bash
git clone https://github.com/Aryandx/recallreach.git
cd recallreach
pip install -r requirements.txt
python -m uvicorn main:app --app-dir backend --port 8000
```

First launch creates the database, runs migrations, pulls the feed and prints
the same credentials. Then open <http://127.0.0.1:8000>.

**Try it:** sign in → **Import stock** → drop in
`samples/pharmacy_inventory_2k.csv` (1,984 lines of realistic pharmacy stock).
You should get **13 alerts** in about three seconds.

---

## What actually happens — the whole flow

```mermaid
flowchart TD
    A["CDSCO public JSON API<br/>104 monthly endpoints"] -->|"HTTP GET · ~10 s"| B[cdsco.py]
    B --> C[normalize.py]
    C -->|"repairs 501 batch codes,<br/>86 encoding faults,<br/>drops 95 duplicates,<br/>excludes 270 placeholders"| D[("SQLite / Postgres<br/>6,356 usable records")]

    E["Purchase register CSV<br/>from billing software"] -->|upload| F[csvimport.py]
    F -->|"column auto-detection,<br/>preview before commit"| G[("inventory")]

    D --> H[matcher.py]
    G --> H
    H -->|"batch 0.60 · product 0.25 · firm 0.15"| I{score}
    I -->|"≥ 0.90"| J["CONFIRMED<br/>strong match"]
    I -->|"0.75 – 0.90"| K["CONFIRM<br/>pharmacist verifies"]
    I -->|"< 0.75"| L["dropped<br/>diagnostics only"]

    J --> M[("alert")]
    K --> M
    M --> N["Severity = CDSCO recall class<br/>I → 24 h · II → 10 d · III → 30 d"]
    N --> O["Email digest · AWS SES"]
    N --> P["Live push · Server-Sent Events"]
    P --> Q["Pharmacist decides"]
    Q -->|"quarantine · return · escalate · dismiss"| R[("append-only ledger")]
    R --> S["Printable register for a Drugs Inspector"]
```

Seven stages. Each one exists because the stage before it produces something
that cannot be used directly.

---

## Stage 1 — Ingest the CDSCO feed

`backend/cdsco.py`

CDSCO publishes NSQ and spurious-drug findings through an **undocumented but
entirely public JSON API**. No key, no login, plain GET.

```
GET /CDSCO/reportingYears?tab=nsq              → ["2019", … "2026"]
GET /CDSCO/publicReportingMonths?year=2026     → ["Jan","Feb", …]   ← bare names
GET /CDSCO/filteredNsqDrugTable?month=Jan-2026 → {"aaData": [ … ]}
GET /CDSCO/filteredSpuriousDrugTable?month=…
```

Two things that are easy to get wrong and cost hours:

- The month list returns **bare month names**, but the table endpoint wants
  `Mon-YYYY`. The client builds that string itself.
- Requests need a browser-like `User-Agent` **and** `X-Requested-With`, or the
  portal returns its HTML shell instead of JSON.

104 monthly endpoints, fetched in about **10 seconds**, yielding ~6,450 raw
records across 2019–2026. Coverage is recorded per run — months fetched, months
failed — because *a partial fetch is more dangerous than a failed one*: the
dashboard looks healthy while batches are missing.

---

## Stage 2 — Normalise (the part that makes it work)

`backend/normalize.py`

The portal inherits defects from the PDFs it is generated from. Every rule below
exists because the defect was **observed in the live feed**, not hypothesised.

| Defect | Count | Why it matters |
|---|---:|---|
| Batch codes containing whitespace or a line break (`03BF226\n0`) | **501** | The batch never matches. Silent false negative — the worst outcome, because the screen still says clear. |
| Text mangled by a failed encoding hop (`â€"`) | **86** | Product and firm names fail comparison. |
| Duplicate records across overlapping months | **95** | The same batch reported several times. |
| Batch column holding a **placeholder**, not a code | **270** | See below — this one is dangerous. |

### The placeholder bug

CDSCO reports findings on unlabelled and counterfeit product, where no batch
code exists. The batch column then holds prose: `Not applicable`,
`Not mentioned`, or bare digits like `6`.

Normalised, `Not applicable` becomes the key `NOTAPPLICABLE` — shared by **22
unrelated records**. Before the guard was added, this was observed matching
veterinary oxytocin to hand sanitiser to loose tablets, and raising alerts that
looked completely legitimate: real CDSCO record, real failure text, correct
batch code.

`is_matchable_batch()` now rejects placeholders, codes under three characters,
purely numeric codes under five digits, and long prose with no digits. Those
records stay **visible and searchable** in the feed — they are real published
findings — but never enter the matching index.

### Encoding repair

The corruption is not the replacement character; it is the `â€` sequence — the
signature of UTF-8 bytes decoded as cp1252 somewhere upstream. Rather than
pattern-matching every variant, the fix reverses the bad hop:

```python
fixed = text.encode("cp1252").decode("utf-8")
```

Applied only when the signature is present, and kept only if it actually removes
the corruption — a blind round-trip can make good text worse.

---

## Stage 3 — Intake (the pharmacist's shelf)

`backend/csvimport.py`

Retyping batch numbers is the slowest step **and** the main cause of missed
matches. Every billing package in Indian retail pharmacy exports a purchase
register, so importing that is both less work and more accurate.

The difficulty is that no two packages agree on column names. Marg says
`Batch No`, another says `BATCH`, a Tally export says `Batch Number`, a
spreadsheet says `batch`. So columns are **detected by alias**, not prescribed:

```
batch_no      ← batch no · batchno · batch number · batch · lot no · lot number
product_name  ← item name · particulars · description · medicine name · brand
quantity      ← qty · closing stock · balance qty · qty on hand
unit_price    ← mrp · rate · ptr · sale rate · selling price
expiry        ← exp · exp date · expdt · date of expiry
```

Also handled, all from looking at real exports:

- **Title rows above the header.** Shop name, licence number, date range. The
  parser scans the first 25 lines for the first row from which both required
  fields can be detected.
- **Delimiter sniffing** — semicolon and tab separated files are common.
- **Encoding** — cp1252 and UTF-8-with-BOM both appear; four are tried in order.
- **Six expiry formats** — `03/27`, `03-2027`, `Mar-27`, `2027-03-31`, `032027`,
  `31/03/2027` — all normalised to the last day of that month.
- **Alias ranking** — `Batch No` must beat a bare `No` column.

Two behaviours that matter operationally:

- **Preview before commit.** Upload returns the mapping, the rows as they would
  be stored, and every problem found. *Nothing is written.* Commit is a second,
  explicit call.
- **Re-import updates, never duplicates.** A register is re-exported regularly;
  importing it twice must not double the shelf.

Writes are batched into single `executemany` statements. The obvious one-row-at-
a-time version issued 1,600 connections and 1,600 fsyncs — **34 seconds** for a
1,600-line file. Batched, the same file lands in **1.4 s**.

---

## Stage 4 — Match (three signals, and a refusal to guess)

`backend/matcher.py`

**Batch numbers are not unique in Indian pharma.** Different manufacturers reuse
short codes freely. This is the single biggest source of false positives, and it
is *not* solvable by tuning a threshold — a batch-only match can score
arbitrarily high on the batch signal alone.

So the weights make it **structurally impossible**:

```python
W_BATCH        = 0.60
W_PRODUCT      = 0.25
W_MANUFACTURER = 0.15
REVIEW_THRESHOLD = 0.75      # ← a perfect batch match alone scores 0.60
```

A perfect batch match with zero corroboration scores **0.60**, which is below the
alert threshold. **No alert can be raised on a batch number alone** — not by
configuration, but by construction. Additionally, `score_pair()` returns `None`
outright when corroboration is under 0.45, so the pure-coincidence case is
dropped rather than shown.

Short or numeric batch codes — the ones most likely to collide — are demoted
further unless the product name independently agrees.

### The two bands

| Band | Score | Shown as | What happens |
|---|---|---|---|
| **CONFIRMED** | ≥ 0.90 | green | still requires a button press — nothing is automatic |
| **CONFIRM** | 0.75 – 0.90 | amber, with reasons listed | pharmacist reads the disagreement, then decides |
| dropped | < 0.75 | not shown | counted in diagnostics only |

The drawer lists *why* in plain language — "Product name differs (37%) — verify
before acting" — not just a number. And **DISMISS is a recorded ledger action**:
a pharmacist who decides a match is wrong leaves the same evidence trail as one
who quarantines.

### Performance

Exact batch equality is an O(1) dictionary hit. Only inventory whose code finds
no exact match pays for a fuzzy scan, and that scan runs inside RapidFuzz's C
extension. Screening **1,607 shelf lines against 5,926 batch keys takes 1.05 s**,
which is what makes re-checking every pharmacy on every publication practical.

---

## Stage 5 — Classify (CDSCO's own recall framework)

`backend/normalize.py`

Severity is **not** a judgement this application makes. It reads which test the
sample failed and applies CDSCO's existing recall classification.

| Class | Failure type | Deadline | Records |
|---|---|---|---:|
| **I** | Sterility, particulate matter, endotoxin (BET), identification failure, misbranded, spurious | **Stop sale 24 h**, recall 72 h | 1,218 |
| **II** | Assay, dissolution, disintegration, pH, uniformity, water content | 10 days | 4,560 |
| **III** | Description, labelling, packaging | 30 days | 578 |

The rules were derived from the **actual distribution** of `str_nsq_result`
across all 6,400 records, not from a textbook. The feed contains bare test names
(`Content`, `BET`, `Water`), full pharmacopoeial sentences, and source-side
misspellings (`Misbrandad`, `alochol`) — all three forms have to hit. Doing this
properly took unclassified records from 686 down to 231.

Two deliberate judgement calls, both erring toward caution:

- An **identification failure** means the sample is not the substance it claims
  to be. That is a wrong-drug event, so it is Class I, not Class III.
- **Unrecognised failure text falls to Class II, not Class III.** An
  unclassified failure should surface for a human to read, not be quietly
  treated as cosmetic.

---

## Stage 6 — Alert and notify

`backend/realtime.py` · `backend/mailer.py`

A background `asyncio` task refreshes the feed **every 4 hours** and re-screens
every shelf. It lives inside the application process, so a single-machine
deployment needs no cron, no container and no n8n. `run_sync` is blocking, so it
runs in a thread and the event loop keeps serving requests.

Changes are pushed to open browsers over **Server-Sent Events** — chosen over
WebSockets because traffic is entirely server-to-client, SSE reconnects on its
own, and it needs no client library.

> Events say *that* something changed, not *what* it now is. The handler
> refetches; the server stays the authority. Patching client state from an event
> payload is how two open tabs drift apart.

Events are **tenant-filtered server-side** — a subscriber only ever receives
events for pharmacies its session belongs to.

Email goes out through **AWS SES**, billed per message (~₹9 per 1,000). With no
credentials configured it writes the rendered HTML to `data/outbox/` instead, so
the demo path needs no AWS account.

n8n remains supported and calls the same `POST /api/sync` endpoint —
`n8n/nsqguard_daily_sync.json` imports directly.

---

## Stage 7 — Act, and the compliance ledger

`backend/ledger.py`

The pharmacist quarantines, returns, escalates or dismisses. Every decision
appends one timestamped line including **the match confidence at the time**.

The ledger is **append-only**, and that is the whole point:

- `ledger.py` exposes no update and no delete function.
- The Supabase policy set (`docs/supabase_rls.sql`) has **no UPDATE or DELETE
  policy at all**, so Postgres refuses those statements — including for the
  service role — plus a trigger as belt and braces.
- The actor comes from the **signed-in session, never the request body**. A
  register whose author can be set by the caller is not evidence of anything.

Correcting an entry means appending a correcting entry, the way a paper register
is corrected. `GET /ledger/export` renders a printable A4 register with batch,
action, actor, timestamp, match confidence and signature blocks for the
pharmacist and the inspecting officer.

---

## Measured accuracy

There is no labelled pharmacy dataset for this task, so one is **constructed
from the feed itself** and the construction is stated openly
(`backend/metrics.py`). Five populations, each testing a different failure mode:

| Group | Expectation | Result |
|---|---|---|
| Failed batch, transcribed exactly | must alert | **40/40** |
| Failed batch, with a transcription slip | must still alert | 32/40 |
| Ordinary stock, never failed | must stay silent | **40/40** |
| **Same batch code, different medicine** | must stay silent | 33/40 |
| Same medicine, a batch never failed | must stay silent | **40/40** |

> The fourth group is the one that matters. Any matcher scores well without it;
> it is what separates a real result from a flattering one.

| | All alerts | **CONFIRMED band only** |
|---|---|---|
| Precision | 91.1% | **100%** |
| Recall | 90.0% | 90.0% |
| False positives | 7 / 200 | **0** |

**Every false positive lands in the CONFIRM band**, where the pharmacist sees
the disagreement and decides. None reach CONFIRMED. That property is asserted by
the self-test, so it cannot silently regress.

```bash
python backend/selftest.py --live     # 90 checks, re-fetches from CDSCO
```

---

## Architecture

```
recallreach/
├── backend/
│   ├── cdsco.py        the only code that talks to the CDSCO portal
│   ├── normalize.py    cleaning, severity classification, placeholder guard
│   ├── csvimport.py    purchase-register import with column auto-detection
│   ├── matcher.py      three-signal scoring and the confidence-band policy
│   ├── metrics.py      labelled-set construction, precision/recall
│   ├── sync.py         the pipeline — n8n, the API and the CLI all call this
│   ├── realtime.py     SSE event bus + the 4-hourly scheduler
│   ├── auth.py         scrypt, sessions, roles, optional Supabase JWT
│   ├── db.py           SQLite / Postgres behind one interface
│   ├── migrations.py   ordered, recorded schema migrations
│   ├── ledger.py       append-only register + printable export
│   ├── mailer.py       AWS SES with a disk fallback
│   ├── stats.py        live statistics, computed never stored
│   ├── selftest.py     90 property checks
│   └── main.py         FastAPI — API, SSE stream, serves the UI
├── frontend/           index.html · app.js · theme.css — no build step, no CDN
├── samples/            four purchase registers + the generator
├── n8n/                importable daily-sync workflow
└── docs/               setup, development notes, RLS policies, build report
```

**Stack:** FastAPI 0.115 · Uvicorn · Pydantic v2 · RapidFuzz · SQLite/Postgres ·
Python 3.12. The frontend is plain HTML/CSS/JS — no framework, no build step, no
CDN, because the page must open on a demo machine with no network.

### Multi-tenancy

Every data route derives its tenant filter from the **signed-in session, never
from the URL**. `require_member` and `require_writer` are the only two ways a
route can obtain a `pharmacy_id`, so a new route cannot accidentally skip the
check. A non-member gets **404, not 403** — telling an outsider that a pharmacy
exists is itself a disclosure.

| Role | Read | Act on stock | Add users |
|---|---|---|---|
| owner | ✔ | ✔ | ✔ |
| pharmacist | ✔ | ✔ | — |
| inspector | ✔ | — | — |

Passwords are scrypt-hashed (n=2¹⁴). Session tokens are stored **hashed**, so a
database leak does not hand over live sessions. Login hashes a dummy password
when the user does not exist, so response time does not reveal which addresses
are registered.

---

## API

| Method | Route | Purpose |
|---|---|---|
| POST | `/api/auth/login` | sign in; sets an HttpOnly session cookie |
| GET | `/api/auth/me` | current user, memberships, role |
| GET | `/api/stream` | Server-Sent Events, filtered to your pharmacies |
| GET | `/api/pharmacy/{id}/overview` | dashboard counters |
| GET | `/api/pharmacy/{id}/alerts` | paginated — `{total, limit, offset, items}` |
| GET | `/api/pharmacy/{id}/inventory` | paginated, server-side search |
| POST | `/api/pharmacy/{id}/import/preview` | parse a CSV, write nothing |
| POST | `/api/pharmacy/{id}/import/commit` | import and screen immediately |
| POST | `/api/pharmacy/{id}/ledger` | record a decision — the only write path |
| GET | `/api/pharmacy/{id}/ledger/export` | printable inspector register |
| GET | `/api/pharmacy/{id}/stats` | live statistics |
| GET | `/api/metrics` | live precision/recall |
| GET | `/api/feed?q=` | search the CDSCO source data |
| POST | `/api/sync` | run the pipeline (n8n calls this) |
| GET | `/api/health` | database, email mode, schema version, scheduler |

Interactive documentation at `/docs` when running.

---

## Deployment

Everything below is **optional**. With no configuration the application runs on
SQLite with local accounts and writes email to disk.

| Need | Service | Cost |
|---|---|---|
| Several pharmacies, isolated | Supabase | free to ~400 pharmacies |
| Real email delivery | AWS SES | ~₹27/month at 3,000 emails |
| Unattended scheduling | n8n | free tier ample |

Set `DATABASE_URL` and the schema is created and migrated on startup; run
`docs/supabase_rls.sql` to enforce tenant separation **in the database** rather
than in application code. Full walkthrough with every link:
[docs/SETUP_AND_CREDENTIALS.md](docs/SETUP_AND_CREDENTIALS.md).

Reasoning, rejected approaches and every bug found during development:
[docs/DEVELOPMENT_NOTES.md](docs/DEVELOPMENT_NOTES.md).

---

## What this deliberately does not do

- **No medical judgement.** Severity is CDSCO's own recall class, derived from
  which test the sample failed.
- **No autonomous action.** Nothing is quarantined, reported or recorded without
  a person pressing a button. Dismissals are recorded too.
- **No claim of completeness.** Parliamentary answers cite larger sample counts
  than the portal publishes. The application reports its coverage and never says
  a shelf is clean — only that nothing on it matches what has been published.
  With an empty shelf it shows "—", not "100% clear".

---

## Known limitations

- **Not yet validated against a real shop's inventory.** The sample registers
  are constructed; every batch, product, firm and failure reason in them is a
  real CDSCO record. The accuracy figures measure the matcher, not real-world
  data-entry quality.
- **Transcription errors remain the weakest signal** — 32/40 on deliberately
  corrupted batch codes. CSV import removes the main cause rather than solving
  the matching problem itself.
- **Supabase RLS is written and reviewed but exercised only against SQLite.**
- **The scheduler is in-process.** Two app instances behind a load balancer would
  mean two schedulers and duplicate emails. Fine on one box; wrong the moment you
  scale horizontally.

---

## Licence & data

CDSCO published NSQ and spurious-drug data, retrieved from
[cdscoonline.gov.in](https://cdscoonline.gov.in/CDSCO/viewPublicNSQDrug) — public
government data, no key required. This tool relays those findings; **recall
powers rest with the regulator.**
