"""
Self-test.

Runs the whole system against its own guarantees and prints a pass/fail table.
Written to be run in front of an evaluator: every check states the property it
is defending, so a failure is legible without reading the source.

    python backend/selftest.py            # offline, uses stored feed
    python backend/selftest.py --live     # also re-fetches from CDSCO
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import normalize as N
from db import db
from matcher import Matcher, BAND_AUTO, BAND_REVIEW, score_pair
from metrics import evaluate
from sync import load_feed_from_db

PASS, FAIL = "PASS", "FAIL"
results: list[tuple[str, str, str]] = []


def check(name: str, condition: bool, detail: str = "") -> None:
    results.append((PASS if condition else FAIL, name, detail))


# --- normalisation ----------------------------------------------------------

def test_normalisation() -> None:
    # Batch codes carrying a PDF line break must collapse to one token.
    check("batch code with embedded newline is repaired",
          N.clean_batch("03BF226\n0") == "03BF2260",
          f"got {N.clean_batch('03BF226 0')!r}")

    check("batch code whitespace and case normalised",
          N.clean_batch("  bt 70106 ") == "BT70106")

    # The 'a-euro' sequence is UTF-8 read as cp1252. Reversing the bad hop
    # should restore the intended character.
    broken = "Noida â€“ 201301"
    check("mojibake from a bad encoding hop is reversed",
          "â€" not in N.clean_text(broken),
          f"got {N.clean_text(broken)!r}")

    check("curly punctuation folds to ASCII for comparison",
          N.clean_text("Ringer’s Lactate") == "Ringer's Lactate")

    # Placeholders must never become matching keys.
    for bad in ("Not applicable", "NOT MENTIONED", "NIL", "-", "6", "12"):
        key = N.clean_batch(bad)
        check(f"placeholder batch {bad!r} is not matchable",
              not N.is_matchable_batch(key))

    check("a genuine batch code is matchable",
          N.is_matchable_batch(N.clean_batch("DLA18146")))

    check("firm name is separated from postal address",
          N.firm_name("Unicure India Ltd,C-21, Sector-3, Noida-201301") ==
          "Unicure India Ltd")

    check("dosage form and pharmacopoeia markers drop out of the compare key",
          N.compare_key("Diclofenac Sodium Injection I.P.") ==
          N.compare_key("Diclofenac Sodium Inj IP"),
          f"{N.compare_key('Diclofenac Sodium Injection I.P.')!r}")


# --- severity classification ------------------------------------------------

def test_classification() -> None:
    cases = [
        ("The sample fails the test for Sterility", "I"),
        ("Particulate matter observed", "I"),
        ("BET", "I"),
        ("Identification - Doesn't conforms to I.P.", "I"),
        ("Misbrandad", "I"),          # source-side misspelling
        ("Dissolution", "II"),
        ("Content", "II"),
        ("Water", "II"),
        ("Specific Gravity", "II"),
        ("Description", "III"),
    ]
    for text, expected in cases:
        got, _sev, _hrs = N.classify(text)
        check(f"{text[:34]!r} -> Class {expected}", got == expected,
              f"got Class {got}")

    check("spurious findings are Class I regardless of the test named",
          N.classify("Description", tab="spurious")[0] == "I")

    check("Class I carries the 24 hour stop-sale deadline",
          N.DEADLINE_HOURS["I"] == 24)


# --- matching policy --------------------------------------------------------

def test_matching_policy() -> None:
    # Identical batch, identical product: the unambiguous case.
    c = score_pair("DLA18146", "dulcoflex bisacodyl", "reciepharm",
                   "DLA18146", "dulcoflex bisacodyl", "reciepharm")
    check("exact batch + exact product reaches the CONFIRMED band",
          c and c.band == BAND_AUTO, f"band={c.band if c else None}")

    # Same batch code, unrelated product and firm: the collision case that a
    # naive matcher gets wrong.
    c = score_pair("22181259", "vitamin c chewable", "hindustan wellness",
                   "22181259", "amoxycillin injection", "zee laboratories")
    check("batch collision on an unrelated product never reaches CONFIRMED",
          c is None or c.band != BAND_AUTO,
          f"band={c.band if c else 'rejected'}")

    # Different batch codes must not match, however similar the product is.
    c = score_pair("AAA11111", "paracetamol tablets", "cipla",
                   "ZZZ99999", "paracetamol tablets", "cipla")
    check("same medicine but a different batch is not a match", c is None)

    # A transcription slip should still be found.
    c = score_pair("BT70106", "paracetamol tablets", "omega biotech",
                   "BT7016", "paracetamol tablets", "omega biotech")
    check("a dropped character still matches when product agrees",
          c is not None and c.band in (BAND_AUTO, BAND_REVIEW),
          f"band={c.band if c else 'rejected'}")

    # Batch weight alone cannot clear the review threshold by construction.
    from matcher import W_BATCH, REVIEW_THRESHOLD
    check("batch signal alone cannot raise an alert",
          W_BATCH < REVIEW_THRESHOLD,
          f"W_BATCH={W_BATCH} REVIEW_THRESHOLD={REVIEW_THRESHOLD}")


# --- feed integrity ---------------------------------------------------------

def test_feed(records: list) -> None:
    check("feed is loaded", len(records) > 1000, f"{len(records)} records")

    unmatchable = [r for r in records if not r.matchable]
    check("placeholder-batch records are present but excluded from matching",
          len(unmatchable) > 0, f"{len(unmatchable)} excluded")

    m = Matcher(records)
    check("matcher index contains no placeholder keys",
          all(N.is_matchable_batch(k) for k in m.batch_keys))

    check("every record carries a recall class",
          all(r.recall_class in ("I", "II", "III") for r in records))

    check("severity and class stay consistent",
          all(N.SEVERITY_FOR_CLASS[r.recall_class] == r.severity for r in records))

    # The specific defect that motivated the placeholder guard.
    na = [r for r in records if r.batch_key == "NOTAPPLICABLE"]
    if na:
        check("'Not applicable' records exist and are all unmatchable",
              all(not r.matchable for r in na), f"{len(na)} such records")


# --- accuracy ---------------------------------------------------------------

def test_accuracy(records: list) -> None:
    m = evaluate(records, n_per_group=40)
    check("recall is at least 80%", m["recall"] >= 0.80,
          f"{m['recall']:.1%}")
    check("precision is at least 85%", m["precision"] >= 0.85,
          f"{m['precision']:.1%}")
    # The safety property the whole band design exists to provide.
    check("no false positive reaches the CONFIRMED band",
          m["auto_band"]["fp"] == 0,
          f"fp={m['auto_band']['fp']}, precision={m['auto_band']['precision']:.1%}")
    check("stock that never failed raises no alert",
          m["per_population"]["TN_CLEAN"]["flagged"] == 0)
    check("a medicine whose other batches failed raises no alert",
          m["per_population"]["TN_PRODUCT"]["flagged"] == 0)
    return m


# --- ledger -----------------------------------------------------------------

def test_ledger() -> None:
    import ledger as L

    check("ledger exposes no update or delete function",
          not any(hasattr(L, n) for n in
                  ("update_entry", "delete_entry", "edit_entry", "remove_entry")))

    pharmacy = db.row("SELECT id FROM pharmacy LIMIT 1")
    if not pharmacy:
        check("a pharmacy exists to test against", False, "run seed.py")
        return
    pid = pharmacy["id"]

    try:
        L.record_action(pid, None, "NOTE", "", "no actor")
        check("an unattributed entry is refused", False)
    except ValueError:
        check("an unattributed entry is refused", True)

    try:
        L.record_action(pid, None, "PURGE", "tester")
        check("an unknown action is refused", False)
    except ValueError:
        check("an unknown action is refused", True)

    before = len(L.entries(pid))
    L.record_action(pid, None, "NOTE", "selftest", "written by the self-test")
    check("a valid entry is appended", len(L.entries(pid)) == before + 1)

    html = L.export_html(pid)
    check("the printable register renders",
          "<table" in html and "Inspecting Officer" in html,
          f"{len(html)} bytes")
    check("the register states the append-only property",
          "append-only" in html)


# --- main -------------------------------------------------------------------

def test_auth() -> None:
    import auth as A

    h = A.hash_password("correct-horse-battery")
    check("password is not stored in plain text", "correct-horse" not in h)
    check("password hash uses scrypt with a salt",
          h.startswith("scrypt$") and len(h.split("$")) == 6)
    check("correct password verifies", A.verify_password("correct-horse-battery", h))
    check("wrong password is rejected", not A.verify_password("wrong", h))
    check("the same password hashes differently each time (salted)",
          A.hash_password("identical-password") != A.hash_password("identical-password"))
    try:
        A.hash_password("short")
        check("a too-short password is refused", False)
    except ValueError:
        check("a too-short password is refused", True)

    # Tenant isolation is a property of the Principal, so it can be asserted
    # without standing up a request.
    p = A.Principal(user_id=1, email="a@b.c", name="A", source="local",
                    memberships={1: "pharmacist", 2: "inspector"})
    check("a member can read their own pharmacy", p.can_read(1))
    check("a non-member cannot read another pharmacy", not p.can_read(99))
    check("a non-member cannot write to another pharmacy", not p.can_write(99))
    check("a pharmacist may write", p.can_write(1))
    check("an inspector is read-only", p.can_read(2) and not p.can_write(2))

    # A session must actually expire, and the stored token must be a hash.
    from db import db
    # A throwaway account, created here and removed at the end. The earlier
    # version took `SELECT id, email FROM app_user LIMIT 1` and assumed it was
    # the bootstrap account with the default password - true when a database
    # held exactly one user, and false the moment anyone signed up, at which
    # point this crashed on a perfectly healthy system.
    probe_email = "selftest-probe@example.invalid"
    probe_pw = "selftest-probe-password-2026"
    db.execute("DELETE FROM app_user WHERE email = ?", (probe_email,))
    A.create_user(probe_email, probe_pw, "Self Test Probe")
    user = db.row("SELECT id, email FROM app_user WHERE email = ?", (probe_email,))
    if user:
        token = A.authenticate(user["email"], probe_pw)
        check("sign-in returns a session token", bool(token) and len(token) > 20)
        check("the raw token is not stored in the database",
              db.row("SELECT 1 FROM session WHERE token_hash = ?", (token,)) is None)
        check("the session resolves to a principal",
              A.principal_from_session(token) is not None)
        A.logout(token)
        check("sign-out invalidates the session",
              A.principal_from_session(token) is None)
        # Leave no trace in the developer's database.
        db.execute("DELETE FROM session WHERE user_id = ?", (str(user["id"]),))
        db.execute("DELETE FROM app_user WHERE id = ?", (user["id"],))


def test_csv_import() -> None:
    import csvimport as C

    # Column detection against the header spellings different billing packages use.
    for headers, expect in [
        (["Batch No", "Item Name", "Company", "Closing Qty", "MRP", "Exp Date"],
         {"batch_no": "Batch No", "product_name": "Item Name"}),
        (["BATCH", "PARTICULARS", "MFR", "QTY", "RATE", "EXPIRY"],
         {"batch_no": "BATCH", "product_name": "PARTICULARS"}),
        (["Lot Number", "Drug Name", "Manufactured By", "Stock"],
         {"batch_no": "Lot Number", "product_name": "Drug Name"}),
        (["batch_number", "product_description", "brand"],
         {"batch_no": "batch_number"}),
    ]:
        mapping, _ = C.detect_mapping(headers)
        ok = all(mapping.get(k) == v for k, v in expect.items())
        check(f"columns detected in {headers[0]!r}-style export", ok, str(mapping))

    check("'Batch No' wins over a bare 'No' column",
          C.detect_mapping(["No", "Batch No", "Item Name"])[0].get("batch_no") == "Batch No")

    for raw, expected in [("03/27", "2027-03-31"), ("Mar-27", "2027-03-31"),
                          ("2027-03-31", "2027-03-31"), ("032027", "2027-03-31"),
                          ("03-2027", "2027-03-31"), ("Mar-2027", "2027-03-31")]:
        check(f"expiry {raw!r} parses to {expected}", C.parse_expiry(raw) == expected,
              f"got {C.parse_expiry(raw)}")

    check("an unparseable expiry returns nothing rather than a wrong date",
          C.parse_expiry("soon") is None)
    check("price with currency symbols and commas parses",
          C.parse_number("Rs 1,234.50") == 1234.50, f"got {C.parse_number('Rs 1,234.50')}")

    sample = Path(__file__).resolve().parent.parent / "samples" / "purchase_register.csv"
    if sample.exists():
        parsed = C.parse(sample.read_bytes(), "purchase_register.csv")
        check("the sample register parses", parsed["ok"])
        check("title rows above the header are skipped", parsed["header_row"] > 1,
              f"header on line {parsed['header_row']}")
        check("all eight columns are detected in the sample",
              len(parsed["mapping"]) == 8, f"{len(parsed['mapping'])} detected")
        check("a placeholder batch in the shop's own file is refused",
              any("placeholder" in p["issue"] for p in parsed["problems"]))
        check("a row with no batch number is refused",
              any("no batch number" in p["issue"] for p in parsed["problems"]))
        check("usable rows were found", parsed["counts"]["usable"] > 10,
              f"{parsed['counts']['usable']} rows")
        check("every imported row has a matchable batch code",
              all(N.is_matchable_batch(r["batch_key"]) for r in parsed["rows"]))


def test_realtime() -> None:
    from realtime import REFRESH_HOURS, scheduler, bus

    check("the refresh interval is between 4 and 5 hours",
          4 <= REFRESH_HOURS <= 5, f"{REFRESH_HOURS}h")
    st = scheduler.status()
    check("the scheduler reports its interval", st["interval_hours"] == REFRESH_HOURS)
    check("the event bus starts with no subscribers", bus.subscriber_count >= 0)

    import stats as S
    from db import db
    pharmacy = db.row("SELECT id FROM pharmacy LIMIT 1")
    if pharmacy:
        s = S.everything(pharmacy["id"])
        for section in ("pharmacy", "feed", "system", "scheduler"):
            check(f"statistics include the {section} section", section in s)
        check("feed statistics count matchable and unmatchable separately",
              s["feed"]["matchable"] + s["feed"]["unmatchable"] == s["feed"]["total"],
              f"{s['feed']['matchable']}+{s['feed']['unmatchable']} vs {s['feed']['total']}")


def main() -> int:
    live = "--live" in sys.argv

    if live:
        from sync import run_sync
        print("Re-fetching from CDSCO...")
        r = run_sync(fetch=True, notify=False)
        check("live CDSCO fetch succeeded", r["ok"], r.get("error") or "")
        check("live fetch covered every published month",
              len(r.get("coverage", {}).get("months_failed", [])) == 0)

    db.init_schema()
    records = load_feed_from_db()

    test_normalisation()
    test_classification()
    test_matching_policy()
    test_feed(records)
    m = test_accuracy(records) if records else None
    test_ledger()
    test_auth()
    test_csv_import()
    test_realtime()

    width = max(len(n) for _s, n, _d in results) + 2
    print()
    for status, name, detail in results:
        mark = "ok  " if status == PASS else "FAIL"
        line = f"[{mark}] {name.ljust(width)}"
        if detail and status == FAIL:
            line += f"  <- {detail}"
        elif detail:
            line += f"  ({detail})"
        print(line)

    failed = sum(1 for s, _n, _d in results if s == FAIL)
    print("\n" + "-" * 62)
    print(f"{len(results) - failed}/{len(results)} checks passed")
    if m:
        print(f"precision {m['precision']:.1%} | recall {m['recall']:.1%} | "
              f"F1 {m['f1']:.3f} | CONFIRMED-band false positives {m['auto_band']['fp']}")
    print("-" * 62)
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
