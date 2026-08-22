# Development notes

Reasoning, decisions, dead ends and bugs found while building NSQ.GUARD. Written
as the work happened rather than reconstructed afterwards, so the mistakes are
still in it. If you are defending this project in a viva, this is the file that
tells you *why* rather than *what*.

---

## 1. The first thing I did was check my own documentation was wrong

Before writing any code I called the CDSCO API to confirm the schema I had
previously written down. It was wrong in three ways:

| I had documented | Actually returns |
|---|---|
| `str_drug_name` | `str_product_name` |
| `str_batch_number` | `str_batch_no` |
| `str_company_name` | `str_manufactured_by` |
| `publicReportingMonths` → `["Jan-2026"]` | `["Jan","Feb",…]` — bare month names |

The spurious-drug tab renames the product column again, to
`product_name_from_dtl`. Had I built from my own notes, every field would have
read as empty and the application would have reported a clean shelf forever —
the worst possible failure, because it looks like success.

**Lesson that shaped everything after:** verify against the live system before
writing the code that depends on it. Every number in the final build report is
computed from a live call for the same reason.

---

## 2. Reading the failure text properly

`str_nsq_result` is free text and I initially classified it with patterns from a
pharmacopoeia textbook. Running that over all 6,400 records left 686 unclassified
— about 11%. Reading the actual distribution showed why:

- The feed frequently contains a **bare test name**: `Content`, `Water`, `BET`,
  `Specific Gravity`. My patterns expected sentences like "does not conform with
  respect to Assay".
- It contains **source-side misspellings**: `Misbrandad`, `alochol`,
  `uniformaly`. These are typed by hand into the source PDFs.
- `BET` is Bacterial Endotoxin Test. Missing it would have classified a
  pyrogen failure as routine.

After rewriting the rules from the observed distribution, unclassified dropped
from 686 to 231, and the remainder are genuinely uninformative (`NSQ`,
`Not applicable`, `Does not conform to I.P.` with no test named). Those stay
labelled "Unspecified" because inventing a category would be dishonest.

**One deliberate judgement call:** an `Identification` failure means the sample
is not the substance it claims to be. I moved it from Class III to **Class I**.
A tablet that is not the drug on the label is a wrong-drug event, not a cosmetic
one. This is the only place I depart from a purely mechanical reading of the
failure text, and it errs toward caution.

**A second one:** unrecognised failure text falls to **Class II, not Class III**.
An unclassified failure should surface for a human to read, not be silently
treated as cosmetic.

---

## 3. The mojibake was not what I assumed

I had documented the corruption as `?` characters replacing apostrophes
(`Ringer?s`). I wrote a regex for that. It matched **zero** records.

Dumping every non-ASCII codepoint showed the real problem: 92 occurrences of
`â€` — the signature of UTF-8 bytes decoded as cp1252 somewhere upstream in
CDSCO's own pipeline. Also present: U+2013 en-dashes (599), curly quotes (355),
and U+2011 non-breaking hyphens.

Pattern-matching each variant would have been endless. Instead the fix reverses
the bad hop:

```python
fixed = text.encode("cp1252").decode("utf-8")
```

applied only when the signature is present, and kept only if it actually removes
the corruption. A blind round-trip can make good text worse, so the guard
matters. 86 records repaired.

The typographic characters are folded to ASCII separately, because `Ringer’s`
and `Ringer's` must compare equal or the matcher misses them.

---

## 4. The bug I am most glad testing caught

After seeding a demo shop, the matcher opened **10 alerts when 6 were planted**.
Inspecting them:

```
[REVIEW] 0.83  Not applicable  shelf=Purport to contain Amoxycillin  feed=Injection Oxytocin Vet. 100 ml
[REVIEW] 0.83  Not applicable  shelf=Purport to contain Amoxycillin  feed=Life Plus Hand Sanitizer
[REVIEW] 0.77  Not applicable  shelf=Purport to contain Amoxycillin  feed=Loose yellow coloured Tablets
```

CDSCO reports findings on **unlabelled and counterfeit product**, where no batch
code exists. The batch column then holds prose: `Not applicable`,
`Not mentioned`. Normalised, that becomes the key `NOTAPPLICABLE`, shared by 22
unrelated records — so veterinary oxytocin, hand sanitiser and loose tablets all
"matched" each other.

Bare numeric codes have the same problem: the feed contains batch numbers `1`,
`6`, `2`, `51`.

Fix: `is_matchable_batch()` rejects placeholders, codes under three characters,
purely numeric codes under five digits, and long prose with no digits. 270
records (4.2%) are affected. They stay **visible and searchable** in the feed —
they are real published findings — but never enter the matching index.

**Why this is the most important bug in the project:** it produces alerts that
look completely legitimate. Correct-looking batch code, real CDSCO record, real
failure text. A pharmacist would have quarantined good stock and lost trust in
the tool permanently.

---

## 5. Then the fix broke my measurement

After adding the guard, exact-match recall dropped to 95%. That made no sense —
exact matches should be 100%.

The labelled-set builder was drawing expected-positives from *all* records,
including the placeholder ones. So the harness was demanding the matcher find
batches it had just been correctly told to ignore, and scoring the safety guard
as a defect.

Fixed by requiring `matchable` when constructing positives. Recall went to 100%
on exact matches and 90.0% overall.

**Lesson:** when you change what the system is allowed to do, check whether the
thing measuring it still measures the right thing. A test suite can be wrong.

---

## 6. Why the matching policy is arithmetic, not a threshold

Batch numbers are not unique in Indian pharma. Different manufacturers reuse
short codes freely. This is the single biggest source of false positives, and it
is not solvable by tuning a threshold, because a batch-only match can score
arbitrarily high on the batch signal alone.

So the weights are chosen to make it **structurally impossible**:

```
W_BATCH = 0.60          REVIEW_THRESHOLD = 0.75
```

A perfect batch match with zero corroboration scores 0.60, which is below the
threshold. No alert can be raised on batch number alone — not by configuration,
but by construction. Additionally, `score_pair` returns `None` outright when
corroboration is under 0.45, so the coincidence case is dropped rather than
shown.

Short or numeric batch codes are demoted further unless the product name
independently agrees.

**Measured result:** 7 false positives out of 200 test items, **all of them in
the CONFIRM band, none in CONFIRMED**. That property is asserted in the self-test
so it cannot silently regress.

---

## 7. Two bands, not a slider

The Round 1 review asked for "a clear policy for uncertain matches and manual
confirmation before quarantine/escalation".

Rejected approaches:

- **A single threshold.** Everything above alerts, everything below vanishes.
  Uncertain matches disappear silently, which is exactly what a pharmacist needs
  to see.
- **A confidence percentage alone.** "83% match" tells a pharmacist nothing
  actionable. 83% of what?

What was built: two bands with different *presentation and required action*.

| Band | Score | Shown as | What happens |
|---|---|---|---|
| CONFIRMED | ≥ 0.90 | green | still requires a button press |
| CONFIRM | 0.75 – 0.90 | amber, with reasons listed | pharmacist reads the disagreement and decides |
| dropped | < 0.75 | not shown | counted in diagnostics only |

Crucially the drawer lists *why* in plain language — "Product name differs (37%)
— verify before acting" — not just a number. And **DISMISS is a recorded ledger
action**. A pharmacist who decides a match is wrong leaves the same evidence
trail as one who quarantines. That is what makes the register complete rather
than flattering.

---

## 8. Authentication: what I built and what I refused to fake

The Round 1 limitation was "single-tenant as it stands". Options considered:

1. **A fake login screen** that accepts anything. Would demo identically and be
   worthless. Refused.
2. **Supabase Auth only.** Requires a cloud account before the app runs at all,
   which kills the zero-credential demo.
3. **Real local auth, with Supabase as an optional second backend.** Chosen.

Both paths converge on one `Principal` object carrying user id, memberships and
role. Every data route derives its tenant filter from that object.

Specific decisions:

- **scrypt from the standard library**, n=2^14. No new dependency, ~60ms per
  login — slow enough to make offline cracking expensive, fast enough not to be
  noticed.
- **Session tokens are stored hashed.** A database leak does not hand over live
  sessions.
- **Login hashes a dummy password when the user does not exist**, so response
  time does not reveal which emails are registered.
- **Non-members get 404, not 403.** Telling an outsider that a pharmacy exists
  is itself a disclosure.
- **The ledger actor comes from the session, never the request body.** A
  register whose author can be set by the caller is not evidence of anything.
  This was originally a request field; removing it was a correctness fix.
- **Supabase JWTs are verified locally** with the project secret (HS256). No
  network call per request. Membership still comes from our own table, because
  "which shop does this person work at" is our domain knowledge, not Supabase's.
- **Inspector is a read-only role.** An inspector reads the register; they do not
  act on a pharmacy's stock.

---

## 9. CSV import is the adoption path, not a convenience

The Round 1 limitation "transcription errors are the weak point" and the recall
figure on corrupted codes (80%) point at the same thing: **manual entry is both
the slowest step and the main source of missed matches.**

Every billing package in Indian retail pharmacy exports a purchase register.
Importing that is less work *and* more accurate than any data-entry screen we
could design.

The hard part is that no two packages agree on column names. Marg says
`Batch No`, another says `BATCH`, a Tally export says `Batch Number`, a
spreadsheet says `batch`. So the importer **detects columns by alias matching**
rather than demanding a template, and shows the mapping it chose.

Details that came from looking at real exports:

- **Title rows above the header.** Exports start with shop name, licence number,
  date range. The parser scans the first 25 lines for the first row from which
  both required fields can be detected.
- **Delimiter sniffing.** Indian exports are often semicolon- or tab-separated.
- **Encoding.** cp1252 and UTF-8-with-BOM are both common; four encodings are
  tried in order.
- **Expiry in six formats.** `03/27`, `03-2027`, `Mar-27`, `2027-03-31`,
  `032027`, `31/03/2027`. All normalise to the last day of that month, because
  that is what a pharmacy expiry date means.
- **Alias ranking.** `Batch No` must beat a bare `No` column. Exact alias match
  scores 1000-rank; a whole-phrase containment scores 500-rank.

Two behaviours that matter operationally:

- **Preview before commit.** Upload returns the mapping, the rows as they would
  be stored, and every problem found. Nothing is written. Commit is a second,
  explicit call.
- **Re-import updates, never duplicates.** A purchase register is re-exported
  regularly. Importing it twice must not double the shelf. Verified in testing:
  second import gave `inserted=0, updated=20`.
- **The same placeholder guard applies to the shop's own file.** A row whose
  batch column says "Not Applicable" is refused with that reason shown, rather
  than imported as a line that can never match.

---

## 10. Real-time: SSE over WebSockets

Traffic is entirely server-to-client — a pharmacist's browser never streams
anything back. That makes Server-Sent Events the right tool:

- Reconnects automatically; no client-side retry logic to get wrong.
- Survives proxies that mangle WebSocket upgrades.
- Needs no client library at all. `new EventSource('/api/stream')`.

Design decisions:

- **Events say *that* something changed, not *what* it now is.** The handler
  refetches. Patching client state from an event payload is how two browsers
  drift apart.
- **Events are tenant-filtered server-side.** A subscriber only receives events
  for pharmacies its session belongs to. Filtering in the browser would mean
  sending other tenants' data to it first.
- **A full queue drops rather than blocks.** A browser that has stopped reading
  must not stall the server; the client resyncs on reconnect anyway.
- **A keepalive comment every 20 seconds.** Without it, nginx and some browsers
  treat an idle connection as dead and a quiet pharmacy loses live updates.
- **`X-Accel-Buffering: no`**, or nginx buffers SSE into uselessness.

---

## 11. The refresh interval, and why it runs in-process

Requirement was a 4–5 hour refresh. CDSCO publishes **monthly**, so anything
under an hour is pure waste. Four hours gives six checks a day at roughly seven
seconds each — a same-day guarantee at negligible cost.

The scheduler is an `asyncio` task inside the application rather than a separate
service, because a single-machine deployment then needs no cron, no container
and no n8n. `run_sync` is blocking (network plus SQLite), so it goes to a thread
and the event loop keeps serving requests while CDSCO is being read.

n8n remains supported and calls the same `POST /api/sync` endpoint. The two do
not conflict: a run that finds nothing new opens no alerts. Having both is
belt-and-braces, not duplication.

**A failed cycle must never kill the loop** — `_tick` catches everything and
publishes a `sync_failed` event instead.

---

## 12. Statistics are computed, never stored

There is not a single stored counter in the statistics module. Every figure is a
query at request time.

A stored counter is a second source of truth. It drifts from the first one, and
then it lies quietly. The tables involved are a few thousand rows with indexes on
the grouped columns, so the queries are cheap enough that caching would be
premature optimisation buying a correctness risk.

The panel deliberately separates three questions:

- **This shelf** — tenant-scoped, the pharmacist's own position.
- **The national feed** — public data, identical for every tenant.
- **Is the system working** — coverage, latency, repair counts, reliability.

The third is there because a partial fetch is more dangerous than a failed one:
the dashboard looks healthy while batches are missing. Coverage percentage is
shown explicitly, and the n8n workflow escalates below 95% even when the run
technically succeeded.

`median_response_minutes` — time from an alert opening to someone acting on it —
is the number a real pilot would actually be judged on.

---

## 13. Things deliberately not built

- **SMS alerts.** At ₹0.12–0.25 per message, SMS would cost more than every
  other service combined. Email first; SMS when there is revenue.
- **OCR of foil strips.** Published accuracy is around 85%. A 15% error rate on
  the primary matching key is worse than useless. CSV import is both cheaper and
  more accurate.
- **Blockchain.** The property wanted is an immutable audit trail. Postgres
  triggers plus an RLS policy with no UPDATE or DELETE gives that, at a fraction
  of the operational cost, and an inspector can read it.
- **A worker queue.** Screening the full national feed against a 500-line shelf
  takes under a second. Redis and Celery would be infrastructure with no problem
  to solve.
- **Client-side filtering of other tenants' data.** Sending it and hiding it is
  not privacy.

---

## 14. Honest state of things

**Fixed since Round 1:**

- Multi-tenant, with real authentication and roles — 17 self-test checks cover it
- CSV import from billing exports, tested against a deliberately messy file
- Automatic refresh every 4 hours, with live push to the browser
- A statistics panel showing coverage, latency and repair counts

**Still true:**

- **Not yet run against a real shop's inventory.** The exemplar register is
  constructed; every batch, product, firm and failure reason in it is a real
  CDSCO record. The accuracy figures measure the matcher, not real-world data
  entry quality. This needs one cooperating pharmacy, not more code.
- **Supabase RLS is written but only exercised on SQLite in the self-test.** The
  policies and the append-only trigger are in `supabase_rls.sql` and are correct
  as far as reading goes, but they have not been run against a live Supabase
  project.
- **The feed is a subset of all testing.** Parliamentary answers cite larger
  sample counts than the portal publishes. Coverage is reported explicitly and
  the application never claims a shelf is clean — only that nothing on it matches
  what has been published.

---

## 15. Numbers, all reproducible

```bash
python backend/selftest.py --live
```

| | |
|---|---|
| Self-test checks | 90, all passing |
| CDSCO months fetched | 104 of 104, ~7s |
| Records retrieved → usable | 6,453 → 6,356 |
| Batch codes repaired | 501 |
| Encoding damage repaired | 86 |
| Duplicates removed | 95 |
| Placeholder codes excluded | 270 |
| Precision / Recall / F1 | 91.1% / 90.0% / 0.906 |
| False positives in CONFIRMED band | **0** |
| CSV import | 20 usable, 2 refused with reasons, 5 alerts raised |
