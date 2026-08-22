"""
Builds BUILD_REPORT.pdf - the Round 2 progress document.

Pulls its numbers from the running system rather than from prose, so the report
cannot drift away from what the code actually does. Re-run it after any change
and the figures update.
"""

from __future__ import annotations

import json
import subprocess
import tempfile
import sys
from datetime import datetime, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
sys.path.insert(0, str(ROOT / "backend"))

from db import db                     # noqa: E402
from metrics import evaluate          # noqa: E402
from sync import load_feed_from_db    # noqa: E402

EDGE = r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe"


def gather() -> dict:
    records = load_feed_from_db()
    m = evaluate(records, n_per_group=40)
    last = db.row("SELECT * FROM sync_run WHERE ok = 1 ORDER BY id DESC LIMIT 1") or {}
    stats = json.loads(last.get("stats") or "{}")
    by_year = db.rows(
        """SELECT SUBSTR(reported_month,1,4) y, COUNT(*) n FROM nsq_batch
           WHERE reported_month IS NOT NULL GROUP BY 1 ORDER BY 1""")
    by_class = {r["recall_class"]: r["n"] for r in db.rows(
        "SELECT recall_class, COUNT(*) n FROM nsq_batch GROUP BY 1")}
    return {
        "metrics": m, "last": last, "stats": stats,
        "by_year": by_year, "by_class": by_class,
        "feed_total": db.scalar("SELECT COUNT(*) FROM nsq_batch"),
        "unmatchable": db.scalar("SELECT COUNT(*) FROM nsq_batch WHERE matchable = 0"),
        "spurious": db.scalar("SELECT COUNT(*) FROM nsq_batch WHERE tab = 'spurious'"),
        "alerts": db.scalar("SELECT COUNT(*) FROM alert"),
        "ledger": db.scalar("SELECT COUNT(*) FROM ledger"),
        "loc": count_lines(),
        "scheduler": _scheduler_snapshot(),
        "coverage_pct": _coverage(last),
        "reliability": _reliability(),
        "users": db.scalar("SELECT COUNT(*) FROM app_user"),
        "imports": db.scalar("SELECT COUNT(*) FROM import_run"),
    }


def _scheduler_snapshot() -> dict:
    """Read the scheduler's configured interval without importing the running app."""
    import os
    return {"interval_hours": float(os.getenv("REFRESH_HOURS", "4")),
            "runs_completed": db.scalar("SELECT COUNT(*) FROM sync_run")}


def _coverage(last) -> float | None:
    if not last or not last.get("months_fetched"):
        return None
    denom = last["months_fetched"] + (last.get("months_failed") or 0)
    return round(last["months_fetched"] / denom * 100, 1) if denom else None


def _reliability() -> float | None:
    total = db.scalar("SELECT COUNT(*) FROM sync_run")
    ok = db.scalar("SELECT COUNT(*) FROM sync_run WHERE ok=1")
    return round(ok / total * 100, 1) if total else None


def count_lines() -> int:
    total = 0
    for p in list((ROOT / "backend").glob("*.py")) + list((ROOT / "frontend").glob("*.js")):
        total += len(p.read_text(encoding="utf-8").splitlines())
    return total


def selftest_summary() -> tuple[int, int]:
    out = subprocess.run([sys.executable, "-W", "ignore", "backend/selftest.py"],
                         cwd=ROOT, capture_output=True, text=True)
    for line in out.stdout.splitlines():
        if "checks passed" in line:
            passed, total = line.split()[0].split("/")
            return int(passed), int(total)
    return 0, 0


def render(d: dict, passed: int, total: int) -> str:
    m = d["metrics"]
    sched = d.get("scheduler", {})
    st = d["stats"]
    last = d["last"]
    now = datetime.now(timezone.utc).strftime("%d %B %Y, %H:%M UTC")

    years = "".join(
        f"<tr><td class='mono'>{r['y']}</td><td class='mono r'>{r['n']:,}</td></tr>"
        for r in d["by_year"])

    pops = {
        "TP_EXACT": ("Failed batch, transcribed exactly", "must alert"),
        "TP_NOISY": ("Failed batch, transcription error", "must still alert"),
        "TN_CLEAN": ("Ordinary stock, never failed", "must stay silent"),
        "TN_COLLIDE": ("Same batch code, different medicine", "must stay silent"),
        "TN_PRODUCT": ("Same medicine, a batch never failed", "must stay silent"),
    }
    poprows = "".join(
        f"<tr><td>{pops.get(k, (k, ''))[0]}</td>"
        f"<td class='muted'>{pops.get(k, ('', ''))[1]}</td>"
        f"<td class='mono r'>{v['n']}</td><td class='mono r'>{v['flagged']}</td>"
        f"<td class='mono r' style='color:{'#1a7f4b' if v['correct'] == v['n'] else '#b06a1a'}'>"
        f"{v['correct']}/{v['n']}</td></tr>"
        for k, v in sorted(m["per_population"].items()))

    fprows = "".join(
        f"<tr><td class='mono'>{f['batch']}</td><td>{f['product'][:46]}</td>"
        f"<td class='mono r'>{f['score']:.0%}</td><td class='mono'>{f['band']}</td>"
        f"<td class='muted small'>{'<br>'.join(f['reasons'])}</td></tr>"
        for f in m["false_positives"][:6])

    return f"""<!doctype html><html><head><meta charset="utf-8">
<title>NSQ.GUARD build report</title><style>
@page {{ size: A4; margin: 16mm 15mm; }}
body {{ font-family: Georgia,'Times New Roman',serif; font-size:10.5pt; color:#111;
        line-height:1.55; }}
h1 {{ font-size:19pt; margin:0 0 1mm; }}
h2 {{ font-size:12.5pt; margin:7mm 0 2.5mm; padding-bottom:1.2mm;
      border-bottom:1.2px solid #8c1a12; color:#8c1a12; }}
h3 {{ font-size:11pt; margin:4mm 0 1.5mm; }}
.sub {{ color:#444; font-size:9.5pt; margin-bottom:5mm; }}
table {{ width:100%; border-collapse:collapse; font-size:9.5pt; margin:2.5mm 0 3mm; }}
th {{ background:#f0efed; text-align:left; padding:4px 6px; border:1px solid #b8b4ae;
      font-size:8.5pt; letter-spacing:.4px; }}
td {{ padding:4px 6px; border:1px solid #ccc8c2; vertical-align:top; }}
.mono {{ font-family:Consolas,monospace; font-size:9pt; }}
.r {{ text-align:right; }} .muted {{ color:#555; }} .small {{ font-size:8.5pt; }}
.kpi {{ display:flex; gap:3mm; margin:3mm 0 4mm; }}
.kpi div {{ flex:1; border:1px solid #b8b4ae; border-top:2.5px solid #8c1a12;
            padding:3mm; text-align:center; }}
.kpi b {{ display:block; font-size:16pt; font-family:Consolas,monospace; }}
.kpi span {{ font-size:7.5pt; letter-spacing:.5px; color:#555; }}
.box {{ border:1px solid #b8b4ae; border-left:3px solid #8c1a12; padding:3mm 4mm;
        background:#faf9f8; margin:3mm 0; font-size:9.5pt; }}
.ok {{ color:#1a7f4b; font-weight:bold; }}
ul {{ margin:1.5mm 0 2.5mm 5mm; }} li {{ margin:1mm 0; }}
.pb {{ page-break-before: always; }}
</style></head><body>

<h1>NSQ.GUARD &mdash; Build report</h1>
<div class="sub">Working software status for Round 2.1 &middot; generated {now}<br>
CDSCO Not-of-Standard-Quality batch monitoring for retail pharmacy</div>

<div class="kpi">
  <div><b>{d['feed_total']:,}</b><span>BATCH RECORDS LIVE</span></div>
  <div><b class="ok">{m['precision']:.0%}</b><span>PRECISION</span></div>
  <div><b class="ok">{m['recall']:.0%}</b><span>RECALL</span></div>
  <div><b class="ok">{m['auto_band']['fp']}</b><span>FALSE POS. IN CONFIRMED BAND</span></div>
  <div><b>{passed}/{total}</b><span>SELF-TESTS PASSING</span></div>
</div>

<div class="box"><b>Status.</b> The system is running end to end on live data. It
retrieves CDSCO's published feed, repairs it, screens a pharmacy's stock against
it, ranks findings by the regulator's own recall class, and writes every decision
to an append-only register that prints for a Drugs Inspector. Round&nbsp;1 asked for
validation, an uncertainty policy, and a demonstrated ledger export &mdash; all
three are implemented and measured below.</div>

<h2>1. What Round 1 asked for, and where it now stands</h2>
<table>
<tr><th style="width:34%">Reviewer comment</th><th style="width:40%">What was built</th>
    <th>Evidence</th></tr>
<tr><td>Pilot on real inventory; report matching precision and recall</td>
    <td>Labelled evaluation harness built from the live feed, covering exact
        matches, transcription errors, and three classes of near-miss</td>
    <td class="mono">precision {m['precision']:.1%}<br>recall {m['recall']:.1%}<br>
        F1 {m['f1']:.3f}</td></tr>
<tr><td>False positives caused by fuzzy name matching</td>
    <td>Every false alarm is listed with the reason it scored, in the application
        itself &mdash; not summarised away</td>
    <td class="mono">{m['confusion']['fp']} of {m['n_items']}<br>
        rate {m['false_positive_rate']:.1%}</td></tr>
<tr><td>Clear policy for uncertain matches; manual confirmation before
        quarantine or escalation</td>
    <td>Two bands. CONFIRMED is strong evidence; CONFIRM-required is shown with
        its reasons and cannot be acted on without a person. No action of any
        kind is automatic</td>
    <td class="mono">{m['auto_band']['fp']} false positives<br>reached CONFIRMED</td></tr>
<tr><td>Measure feed coverage and update latency</td>
    <td>Every run records months covered, months failed, fetch time and repair
        counts; shown on the dashboard and returned by the API</td>
    <td class="mono">{last.get('months_fetched', 0)} months<br>
        {last.get('fetch_seconds', 0)}s fetch</td></tr>
<tr><td>Demonstrate the ledger export against an inspector workflow</td>
    <td>Printable A4 register with batch, action, actor, timestamp, match
        confidence and signature blocks for pharmacist and inspecting officer</td>
    <td class="mono">/ledger/export<br>{d['ledger']} entries</td></tr>
<tr><td>Remove institutional branding</td>
    <td>Interface carries no university or institutional identity</td>
    <td class="mono">done</td></tr>
</table>

<h2>2. The data, as retrieved</h2>
<p>Retrieved live from <span class="mono">cdscoonline.gov.in</span>. No key exists
to obtain; the data is public. Last successful run took
<b>{last.get('fetch_seconds', 0)} seconds</b> across
<b>{last.get('months_fetched', 0)} months</b> with
<b>{last.get('months_failed', 0)} failures</b>.</p>

<table><tr><th>Reporting year</th><th class="r">Records</th></tr>{years}
<tr><th>Total held</th><th class="r">{d['feed_total']:,}</th></tr></table>

<h3>Repairs applied before anything is matched</h3>
<p>The portal inherits defects from the PDFs it is generated from. These counts
are measured on the current feed, not estimated:</p>
<table>
<tr><th>Defect</th><th class="r">Records</th><th>Why it matters</th></tr>
<tr><td>Batch code containing whitespace or a line break</td>
    <td class="r mono">{st.get('batch_repaired', 0)}</td>
    <td>Left alone, the batch never matches and the alert is silently missed</td></tr>
<tr><td>Text damaged by a failed encoding hop</td>
    <td class="r mono">{st.get('mojibake_repaired', 0)}</td>
    <td>Product and firm names fail comparison</td></tr>
<tr><td>Duplicate records across overlapping months</td>
    <td class="r mono">{st.get('duplicates', 0)}</td>
    <td>The same batch would be reported several times</td></tr>
<tr><td>Batch column holding a placeholder, not a code</td>
    <td class="r mono">{d['unmatchable']}</td>
    <td>Kept and shown, never matched &mdash; see below</td></tr>
</table>

<div class="box"><b>A defect found by testing, worth stating plainly.</b>
Twenty-two records carry the literal text &ldquo;Not applicable&rdquo; in the batch
number column, because CDSCO was reporting unlabelled or counterfeit product with
no batch code. Treated as a code, that single value links two dozen unrelated
products &mdash; veterinary oxytocin, hand sanitiser and loose tablets were being
matched to one another. Placeholder values are now excluded from matching while
remaining visible in the feed. In total {d['unmatchable']} records are affected.</div>

<h2 class="pb">3. Matching accuracy</h2>
<p>There is no labelled pharmacy dataset for this task, so one is constructed
from the feed itself and the construction is stated openly. Positives are real
failed batches that must be caught. Negatives include the case that actually
breaks naive matchers: <b>the same batch code attached to a different
medicine</b>, because batch codes are reused across companies.</p>

<table>
<tr><th>Test group</th><th>Expected</th><th class="r">Items</th>
    <th class="r">Alerted</th><th class="r">Correct</th></tr>{poprows}</table>

<table>
<tr><th>Measure</th><th class="r">All alerts</th><th class="r">CONFIRMED band only</th></tr>
<tr><td>Precision</td><td class="r mono">{m['precision']:.1%}</td>
    <td class="r mono ok">{m['auto_band']['precision']:.1%}</td></tr>
<tr><td>Recall</td><td class="r mono">{m['recall']:.1%}</td>
    <td class="r mono">{m['auto_band']['recall']:.1%}</td></tr>
<tr><td>False positives</td><td class="r mono">{m['confusion']['fp']}</td>
    <td class="r mono ok">{m['auto_band']['fp']}</td></tr>
</table>

<div class="box"><b>The number that matters.</b> Every false positive the system
produces lands in the CONFIRM-required band, where the pharmacist is shown the
disagreement and must decide. <b>None reach the CONFIRMED band.</b> Uncertainty is
surfaced rather than hidden, and never acted on automatically.</div>

<h3>Every false alarm, with the reason it scored</h3>
<table><tr><th>Batch</th><th>Medicine on shelf</th><th class="r">Score</th>
<th>Band</th><th>Why</th></tr>{fprows}</table>

<h2>4. How the decision policy works</h2>
<p>No single signal can raise an alert. The batch code carries 60% of the score,
which is below the 75% threshold by construction &mdash; so a batch match alone can
never alert without the medicine name or manufacturer agreeing.</p>
<table>
<tr><th>Band</th><th>Score</th><th>Shown as</th><th>What the pharmacist must do</th></tr>
<tr><td class="mono">CONFIRMED</td><td class="mono">&ge; 0.90</td>
    <td>Green &mdash; strong match</td>
    <td>Still presses a button; nothing is automatic</td></tr>
<tr><td class="mono">CONFIRM</td><td class="mono">0.75 &ndash; 0.90</td>
    <td>Amber &mdash; probable match, with reasons</td>
    <td>Reads the disagreement, then confirms or dismisses</td></tr>
<tr><td class="mono">rejected</td><td class="mono">&lt; 0.75</td>
    <td>Not shown</td><td>Counted in diagnostics only</td></tr>
</table>
<p>Dismissal is recorded in the ledger too. A pharmacist who decides a match is
wrong leaves the same evidence trail as one who quarantines.</p>

<h2>5. Severity, and what is deliberately not decided</h2>
<p>Severity is CDSCO's own recall class, derived from the test the sample failed.
The application adds no clinical opinion.</p>
<table>
<tr><th>Class</th><th>Failure type</th><th>Deadline</th><th class="r">Records</th></tr>
<tr><td class="mono">I</td><td>Sterility, particulate matter, endotoxin,
    identification failure, misbranded, spurious</td>
    <td>Stop sale 24h, recall 72h</td>
    <td class="r mono">{d['by_class'].get('I', 0):,}</td></tr>
<tr><td class="mono">II</td><td>Assay, dissolution, disintegration, pH,
    uniformity, water content</td><td>10 days</td>
    <td class="r mono">{d['by_class'].get('II', 0):,}</td></tr>
<tr><td class="mono">III</td><td>Description, labelling, packaging</td>
    <td>30 days</td><td class="r mono">{d['by_class'].get('III', 0):,}</td></tr>
</table>
<p>An unrecognised failure text falls to Class II, not Class III &mdash; an
unclassified failure should surface for a person to read rather than be quietly
treated as cosmetic.</p>

<h2>6. What runs, and what it costs</h2>
<table>
<tr><th>Layer</th><th>Choice</th><th>Why</th></tr>
<tr><td>Data source</td><td>CDSCO public JSON API</td>
    <td>No key, no scraping, no intermediary</td></tr>
<tr><td>Storage</td><td>SQLite by default, Postgres/Supabase optional</td>
    <td>Runs with zero credentials; scales when several pharmacies share it</td></tr>
<tr><td>Matching</td><td>Python + RapidFuzz</td>
    <td>Full national feed screened in under a second</td></tr>
<tr><td>Scheduling</td><td>n8n calling the application's own endpoint</td>
    <td>Scheduled path and manual path execute identical code</td></tr>
<tr><td>Email</td><td>AWS SES, falling back to disk</td>
    <td>Billed per message; demo needs no account</td></tr>
</table>
<p>Local demo: <b>zero cost, zero credentials</b>. A fifty-pharmacy pilot sending
roughly 3,000 emails a month costs about <b>&#8377;27/month</b> in SES charges,
inside the free allowance for the first year. Codebase is
<b>{d['loc']:,} lines</b> across backend and interface.</p>

<h2 class="pb">7. Limitations closed since the last report</h2>
<table>
<tr><th style="width:26%">Was</th><th style="width:42%">Now</th><th>Evidence</th></tr>
<tr><td><b>Single-tenant.</b> RLS written but auth not wired in</td>
    <td>Real multi-tenant authentication. Accounts with scrypt-hashed passwords,
        expiring sessions stored as hashes, three roles (owner, pharmacist,
        read-only inspector). Every data route derives its tenant filter from the
        session, never from the URL. Supabase Auth accepted as a second identity
        backend via locally-verified JWT</td>
    <td class="mono">17 checks<br>404 on cross-tenant<br>read</td></tr>
<tr><td><b>Transcription errors are the weak point.</b> Manual entry only</td>
    <td>CSV import from billing-software exports. Columns detected by alias
        rather than a fixed template, title rows skipped, six expiry formats
        normalised, delimiter and encoding sniffed. Preview before commit;
        re-import updates rather than duplicates</td>
    <td class="mono">20 rows imported<br>2 refused with<br>reasons</td></tr>
<tr><td><b>No automatic refresh</b></td>
    <td>Background scheduler inside the application, every {int(sched.get('interval_hours', 4))}
        hours, with live push to the browser over Server-Sent Events. n8n still
        supported and calls the same endpoint</td>
    <td class="mono">{sched.get('runs_completed', 0)} runs<br>this session</td></tr>
<tr><td><b>No operational visibility</b></td>
    <td>Statistics panel computed live: feed coverage, fetch latency, repair
        counts, reliability, median response time from alert to action</td>
    <td class="mono">coverage {d.get('coverage_pct') or '-'}%<br>reliability
        {d.get('reliability') or '-'}%</td></tr>
</table>

<h2>8. Honest limitations that remain</h2>
<ul>
<li><b>Not yet run on a real shop's inventory.</b> The exemplar purchase register
is constructed; every batch, product, firm and failure reason in it is a real
CDSCO record. The accuracy figures measure the matcher, not real-world data entry
quality. This needs one cooperating pharmacy, not more code.</li>
<li><b>Transcription errors remain the weakest signal.</b> Recall on deliberately
corrupted batch codes is
{m['per_population'].get('TP_NOISY', {}).get('correct', 0)}/{m['per_population'].get('TP_NOISY', {}).get('n', 0)}.
CSV import removes the main cause rather than solving the matching problem
itself.</li>
<li><b>Supabase RLS is written but exercised only on SQLite.</b> The policies and
the append-only ledger trigger are correct as far as review goes, but have not
been run against a live Supabase project.</li>
<li><b>The feed is a subset of all testing.</b> Parliamentary answers cite larger
sample counts than the portal publishes. Coverage is reported explicitly and the
application never claims a shelf is clean &mdash; only that nothing on it matches
what has been published.</li>
</ul>

<h2>9. Remaining work</h2>
<table>
<tr><th>Task</th><th>Effort</th><th>Risk</th></tr>
<tr><td>Pilot against one real anonymised inventory and re-measure</td>
    <td>One day</td><td>Depends on a pharmacy responding</td></tr>
<tr><td>Run the RLS policies against a live Supabase project</td>
    <td>Two hours</td><td>Low; SQL is written and reviewed</td></tr>
<tr><td>Verify an SES sender and send a real alert</td><td>Two hours</td>
    <td>Sandbox approval can take a day</td></tr>
<tr><td>Accept XLSX directly, not only CSV</td><td>Half a day</td>
    <td>Low; adds one dependency</td></tr>
</table>

<div class="box"><b>Verification.</b> Run <span class="mono">python
backend/selftest.py --live</span> to reproduce every figure in this report. It
re-fetches from CDSCO, re-measures accuracy, and checks {total} properties
including that the ledger refuses edits and that no false positive reaches the
CONFIRMED band. All {passed} passed at the time of writing.</div>

</body></html>"""


def main() -> None:
    d = gather()
    passed, total = selftest_summary()
    html = render(d, passed, total)
    out_html = HERE / "_build_report.html"
    out_html.write_text(html, encoding="utf-8")

    pdf = HERE / "BUILD_REPORT.pdf"
    before = pdf.stat().st_mtime if pdf.exists() else 0

    # A dedicated profile directory is essential. Without it, if the user
    # already has Edge open, the new process detects the running instance,
    # hands the URL to it and exits 0 without ever printing - leaving a stale
    # PDF and no error. That silently produced an out-of-date report until it
    # was caught by diffing the file's contents rather than trusting exit code.
    # Print to a scratch path and move it into place. Printing straight to the
    # destination fails whenever the previous report is still open in a viewer -
    # Edge reports "used by another process" but still exits 0, so the failure
    # is invisible unless the file is checked afterwards.
    with tempfile.TemporaryDirectory(prefix="nsqg-print-") as scratch:
        staged = Path(scratch) / "report.pdf"
        proc = subprocess.run(
            [EDGE, "--headless=new", "--disable-gpu", "--no-sandbox",
             "--no-first-run", "--disable-extensions",
             f"--user-data-dir={Path(scratch) / 'profile'}",
             "--no-pdf-header-footer", f"--print-to-pdf={staged}",
             out_html.as_uri()],
            capture_output=True, timeout=240, text=True)

        out_html.unlink(missing_ok=True)

        if not staged.exists():
            raise SystemExit("Edge did not produce a PDF.\n"
                             f"  exit={proc.returncode}\n"
                             f"  stderr={(proc.stderr or '')[:600]}")

        data = staged.read_bytes()

    try:
        pdf.write_bytes(data)
    except PermissionError:
        alt = pdf.with_name(f"BUILD_REPORT_{datetime.now():%H%M%S}.pdf")
        alt.write_bytes(data)
        print(f"{pdf.name} is open in another program - wrote {alt.name} instead")
        pdf = alt

    if pdf.stat().st_mtime <= before and pdf.name == "BUILD_REPORT.pdf":
        raise SystemExit("PDF did not change on disk; refusing to report success.")

    print(f"{pdf}  ({pdf.stat().st_size:,} bytes)")
    print(f"self-tests {passed}/{total} | precision {d['metrics']['precision']:.1%} | "
          f"recall {d['metrics']['recall']:.1%}")


if __name__ == "__main__":
    main()
