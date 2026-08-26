"""
Purchase-register CSV import.

This is the adoption path. Asking a pharmacist to retype several hundred batch
numbers is how a tool goes unused, and retyping is also where transcription
errors enter - the single biggest cause of missed matches in our own accuracy
measurements. Every billing package in Indian retail pharmacy can export a
purchase register to CSV or Excel, so importing that file is both less work and
more accurate than any manual entry screen.

The difficulty is that no two packages agree on column names. Marg calls it
"Batch No", Vasu calls it "BATCH", a Tally export calls it "Batch Number", and
a hand-made sheet calls it "batch". So the importer detects columns by matching
header text against known aliases rather than demanding a fixed template, and
reports the mapping it chose so the pharmacist can see and correct it before
anything is written.

Nothing is committed on the first call. Upload returns a preview - the detected
mapping, the rows as they would be stored, and every problem found. The commit
is a second, explicit call.
"""

from __future__ import annotations

import csv
import io
import json
import re
from datetime import datetime, timezone

from db import db
from normalize import clean_batch, clean_text, is_matchable_batch

# Header aliases, lower-cased and stripped of punctuation before comparison.
# Ordered by specificity: "batch no" must win over a bare "no".
FIELD_ALIASES: dict[str, list[str]] = {
    "batch_no": [
        "batch no", "batchno", "batch number", "batch", "batch code", "bno",
        "b no", "batch/lot", "lot no", "lot number", "lot",
    ],
    "product_name": [
        "product name", "item name", "medicine name", "drug name", "particulars",
        "description", "product", "item", "medicine", "name of product",
        "product description", "item description", "brand name", "brand",
    ],
    "manufacturer": [
        "manufacturer", "manufactured by", "company", "company name", "mfr",
        "mfg by", "make", "marketed by", "supplier company", "firm",
    ],
    "quantity": [
        "quantity", "qty", "closing stock", "stock", "balance qty", "bal qty",
        "closing qty", "current stock", "qty on hand", "free qty", "pack qty",
    ],
    "unit": ["unit", "uom", "pack", "packing", "unit of measure"],
    "unit_price": [
        "mrp", "rate", "unit price", "price", "sale rate", "selling price",
        "ptr", "pts", "mrp rs", "rate per unit",
    ],
    "expiry": [
        "expiry", "exp", "exp date", "expiry date", "expdt", "exp dt",
        "date of expiry", "expires",
    ],
    "supplier": [
        "supplier", "distributor", "vendor", "party", "party name",
        "supplier name", "purchased from", "seller",
    ],
}

REQUIRED = ("batch_no", "product_name")

_MONTHS = {m: i for i, m in enumerate(
    ["jan", "feb", "mar", "apr", "may", "jun",
     "jul", "aug", "sep", "oct", "nov", "dec"], start=1)}


def _norm_header(h: str) -> str:
    return re.sub(r"[^a-z0-9 ]+", " ", (h or "").strip().lower()).strip()


def detect_mapping(headers: list[str]) -> tuple[dict[str, str], list[str]]:
    """
    Map our field names onto the file's actual column names.
    Returns (mapping, unmatched_headers).
    """
    normalised = {h: _norm_header(h) for h in headers}
    mapping: dict[str, str] = {}
    claimed: set[str] = set()

    for field, aliases in FIELD_ALIASES.items():
        best = None
        best_score = 0
        for header, norm in normalised.items():
            if header in claimed or not norm:
                continue
            for rank, alias in enumerate(aliases):
                # Exact alias match is strongest; a header that contains the
                # alias as a whole phrase is next. Later aliases score lower so
                # "batch no" beats "batch" when both are present.
                if norm == alias:
                    score = 1000 - rank
                elif re.search(rf"\b{re.escape(alias)}\b", norm):
                    score = 500 - rank
                else:
                    continue
                if score > best_score:
                    best, best_score = header, score
        if best:
            mapping[field] = best
            claimed.add(best)

    unmatched = [h for h in headers if h not in claimed and h.strip()]
    return mapping, unmatched


def _sniff(text: str) -> str:
    """Indian exports are often semicolon- or tab-separated."""
    sample = text[:4096]
    try:
        return csv.Sniffer().sniff(sample, delimiters=",;\t|").delimiter
    except csv.Error:
        counts = {d: sample.count(d) for d in ",;\t|"}
        return max(counts, key=counts.get) if max(counts.values()) else ","


def parse_number(value, default=0):
    if value is None:
        return default
    text = re.sub(r"[^0-9.\-]", "", str(value))
    if not text or text in ("-", ".", "-."):
        return default
    try:
        return float(text)
    except ValueError:
        return default


def parse_expiry(value) -> str | None:
    """
    Expiry on a pharmacy register is a month, written a dozen different ways:
    '03/27', '03-2027', 'Mar-27', '2027-03-31', '032027'.
    Normalised to the last day of that month, which is what the date means.
    """
    text = clean_text(value)
    if not text:
        return None

    m = re.match(r"^(\d{4})-(\d{1,2})(?:-(\d{1,2}))?$", text)
    if m:
        y, mo = int(m.group(1)), int(m.group(2))
        return _end_of_month(y, mo) if not m.group(3) else \
            f"{y:04d}-{mo:02d}-{int(m.group(3)):02d}"

    m = re.match(r"^([A-Za-z]{3,})[-/\s]*(\d{2,4})$", text)
    if m:
        mo = _MONTHS.get(m.group(1)[:3].lower())
        if mo:
            return _end_of_month(_year(m.group(2)), mo)

    m = re.match(r"^(\d{1,2})[-/](\d{2,4})$", text)
    if m:
        mo, y = int(m.group(1)), _year(m.group(2))
        if 1 <= mo <= 12:
            return _end_of_month(y, mo)

    m = re.match(r"^(\d{1,2})[-/](\d{1,2})[-/](\d{2,4})$", text)
    if m:
        d, mo, y = int(m.group(1)), int(m.group(2)), _year(m.group(3))
        if 1 <= mo <= 12:
            return f"{y:04d}-{mo:02d}-{min(d, 28):02d}"

    if re.fullmatch(r"\d{6}", text):          # 032027
        mo, y = int(text[:2]), int(text[2:])
        if 1 <= mo <= 12:
            return _end_of_month(y, mo)
    return None


def _year(raw: str) -> int:
    y = int(raw)
    return y if y > 100 else 2000 + y


def _end_of_month(year: int, month: int) -> str:
    if month == 12:
        nxt = datetime(year + 1, 1, 1)
    else:
        nxt = datetime(year, month + 1, 1)
    return (nxt.replace(day=1) - __import__("datetime").timedelta(days=1)).date().isoformat()


def parse(content: bytes | str, filename: str = "") -> dict:
    """
    Parse and validate without writing anything.
    Returns a preview: mapping, rows, problems, counts.
    """
    if isinstance(content, bytes):
        # Refuse binary before decoding. The latin-1 fallback below is a
        # deliberate last resort that decodes *any* byte sequence, which is
        # right for a mangled export and wrong for a .zip or an .exe: without
        # this check an executable is happily 'parsed' into nonsense rows
        # instead of being rejected with a message a pharmacist can act on.
        if b"\x00" in content[:8192]:
            raise ValueError(
                "this does not look like a CSV file - it contains binary "
                "data. Export the register as CSV and try again.")
        if not content.strip():
            raise ValueError("the file is empty")

        # Billing exports are frequently cp1252 or UTF-8 with a BOM.
        for encoding in ("utf-8-sig", "utf-8", "cp1252", "latin-1"):
            try:
                text = content.decode(encoding)
                break
            except UnicodeDecodeError:
                continue
        else:
            text = content.decode("utf-8", errors="replace")
    else:
        text = content

    text = text.replace("\r\n", "\n").replace("\r", "\n")
    # A second, softer check for binary that carried no NUL byte. A real
    # register is overwhelmingly printable; control characters beyond tab and
    # newline, or a run of replacement characters, mean this is not an export.
    sample = text[:8192]
    if sample:
        odd = sum(1 for ch in sample
                  if ord(ch) < 32 and ch not in "\t\n")
        odd += sample.count("\ufffd")
        if odd > len(sample) * 0.05:
            raise ValueError(
                "this does not look like a CSV file - most of it is not "
                "readable text. Export the register as CSV and try again.")

    lines = [ln for ln in text.split("\n")]

    # Exports often carry title rows above the real header ("PURCHASE REGISTER",
    # shop name, date range). The header is the first line that a mapping can be
    # detected from with both required fields present.
    delimiter = _sniff(text)
    header_index, mapping, unmatched = None, {}, []
    for i, line in enumerate(lines[:25]):
        if not line.strip():
            continue
        cells = next(csv.reader([line], delimiter=delimiter), [])
        if len(cells) < 2:
            continue
        candidate, unmatched_c = detect_mapping(cells)
        if all(f in candidate for f in REQUIRED):
            header_index, mapping, unmatched = i, candidate, unmatched_c
            break

    if header_index is None:
        return {
            "ok": False,
            "error": "Could not find a header row containing both a batch number "
                     "and a product name column.",
            "delimiter": delimiter,
            "headers_seen": next(csv.reader([lines[0]], delimiter=delimiter), [])
            if lines else [],
            "expected": {k: v[:5] for k, v in FIELD_ALIASES.items() if k in REQUIRED},
            "rows": [], "problems": [], "mapping": {},
        }

    body = "\n".join(lines[header_index:])
    reader = csv.DictReader(io.StringIO(body), delimiter=delimiter)

    rows: list[dict] = []
    problems: list[dict] = []
    seen: set[str] = set()

    for line_no, raw in enumerate(reader, start=header_index + 2):
        get = lambda f: raw.get(mapping[f]) if f in mapping else None  # noqa: E731

        batch_raw = clean_text(get("batch_no"))
        product = clean_text(get("product_name"))

        if not batch_raw and not product:
            continue                                    # blank / spacer row
        if not batch_raw:
            problems.append({"line": line_no, "issue": "no batch number",
                             "detail": product[:60]})
            continue
        if not product:
            problems.append({"line": line_no, "issue": "no product name",
                             "detail": batch_raw[:60]})
            continue

        batch_key = clean_batch(batch_raw)
        if not is_matchable_batch(batch_key):
            # Same guard the feed side uses. A placeholder in the shop's own
            # register cannot be matched either, and saying so is better than
            # importing a row that can never produce an alert.
            problems.append({"line": line_no,
                             "issue": "batch code is a placeholder, not a code",
                             "detail": f"{batch_raw[:30]} ({product[:34]})"})
            continue

        dedup = f"{batch_key}|{product.lower()}"
        if dedup in seen:
            problems.append({"line": line_no, "issue": "duplicate row in file",
                             "detail": f"{batch_raw[:24]} {product[:34]}"})
            continue
        seen.add(dedup)

        qty = int(parse_number(get("quantity"), 0))
        expiry = parse_expiry(get("expiry"))
        if "expiry" in mapping and get("expiry") and not expiry:
            problems.append({"line": line_no, "issue": "expiry date not understood",
                             "detail": str(get("expiry"))[:30]})

        rows.append({
            "line": line_no,
            "batch_no": batch_raw,
            "batch_key": batch_key,
            "product_name": product,
            "manufacturer": clean_text(get("manufacturer")),
            "quantity": qty,
            "unit": clean_text(get("unit")) or "units",
            "unit_price": round(parse_number(get("unit_price"), 0), 2),
            "expiry": expiry,
            "supplier": clean_text(get("supplier")),
        })

    return {
        "ok": True,
        "filename": filename,
        "delimiter": delimiter,
        "header_row": header_index + 1,
        "mapping": mapping,
        "unmatched_columns": unmatched,
        "missing_optional": [f for f in FIELD_ALIASES if f not in mapping],
        "rows": rows,
        "problems": problems,
        "counts": {
            "usable": len(rows),
            "problems": len(problems),
            "zero_quantity": sum(1 for r in rows if r["quantity"] <= 0),
        },
    }


def commit(pharmacy_id: int, parsed: dict, actor: str,
           filename: str = "", replace: bool = False) -> dict:
    """
    Write the parsed rows, then screen the shelf immediately.

    An existing line with the same batch and product is updated rather than
    duplicated - a purchase register is re-exported regularly, and importing it
    twice must not double the shelf.
    """
    if not parsed.get("ok"):
        raise ValueError(parsed.get("error", "file could not be parsed"))
    rows = parsed["rows"]
    if not rows:
        raise ValueError("no usable rows in the file")

    stamp = datetime.now(timezone.utc).isoformat(timespec="seconds")

    if replace:
        # Alerts reference inventory, so retire lines rather than deleting them
        # and orphaning the ledger's history.
        db.execute("UPDATE inventory SET status = 'REPLACED', quantity = 0 "
                   "WHERE pharmacy_id = ? AND status = 'ON_SHELF'", (pharmacy_id,))

    # Recompute the key exactly the way the matcher does, rather than trusting
    # SQL string functions to agree with clean_batch().
    existing: dict[tuple[str, str], int] = {}
    for r in db.rows("SELECT id, batch_no, product_name FROM inventory WHERE pharmacy_id = ?",
                     (pharmacy_id,)):
        existing[(clean_batch(r["batch_no"]), (r["product_name"] or "").lower())] = r["id"]

    # Sort into two batches and write each in a single statement.
    #
    # The obvious version issues one INSERT or UPDATE per row, and each of those
    # opens its own connection and its own transaction. On a 1,600-line register
    # that is 1,600 connections and 1,600 fsyncs - measured at 34 seconds, which
    # is long enough that a pharmacist assumes the import has hung. Batched, the
    # same file lands in well under a second.
    to_insert: list[tuple] = []
    to_update: list[tuple] = []

    for r in rows:
        key = (r["batch_key"], r["product_name"].lower())
        if key in existing:
            to_update.append((
                r["quantity"], r["unit"], r["unit_price"], r["expiry"],
                r["supplier"] or None, r["manufacturer"], r["manufacturer"],
                existing[key],
            ))
        else:
            to_insert.append((
                pharmacy_id, r["batch_no"], r["product_name"], r["manufacturer"],
                r["quantity"], r["unit"], r["unit_price"], r["expiry"],
                r["supplier"], stamp,
            ))

    db.executemany(
        """UPDATE inventory SET quantity = ?, unit = ?, unit_price = ?,
               expiry = COALESCE(?, expiry), supplier = COALESCE(?, supplier),
               manufacturer = CASE WHEN ? <> '' THEN ? ELSE manufacturer END,
               status = 'ON_SHELF'
           WHERE id = ?""",
        to_update,
    )
    db.executemany(
        """INSERT INTO inventory
           (pharmacy_id,batch_no,product_name,manufacturer,quantity,unit,
            unit_price,expiry,supplier,added_at,status)
           VALUES (?,?,?,?,?,?,?,?,?,?,'ON_SHELF')""",
        to_insert,
    )
    inserted, updated = len(to_insert), len(to_update)

    from sync import load_feed_from_db, screen_pharmacy
    opened = screen_pharmacy(pharmacy_id, load_feed_from_db())

    run_id = db.insert_returning_id(
        """INSERT INTO import_run
           (pharmacy_id,filename,actor,rows_total,rows_imported,rows_updated,
            rows_skipped,alerts_opened,mapping,problems,created_at)
           VALUES (?,?,?,?,?,?,?,?,?,?,?)""",
        (pharmacy_id, filename or parsed.get("filename", ""), actor,
         len(rows) + len(parsed["problems"]), inserted, updated,
         len(parsed["problems"]), opened,
         json.dumps(parsed["mapping"]), json.dumps(parsed["problems"][:50]), stamp),
    )

    _mirror_import(pharmacy_id, run_id)

    return {
        "import_id": run_id, "inserted": inserted, "updated": updated,
        "skipped": len(parsed["problems"]), "alerts_opened": opened,
    }


def _mirror_import(pharmacy_id: int, run_id: int) -> None:
    """
    Copy the imported register, the alerts it raised, and the run record to
    MongoDB.

    Done in bulk after the transaction rather than per row: a two-thousand-line
    register is two round trips, not two thousand. Best-effort throughout - a
    pharmacy that cannot reach Atlas must still be able to screen its shelf.
    """
    try:
        import mongo
        if not mongo.enabled():
            return
        mongo.mirror_inventory_rows(
            db.rows("SELECT * FROM inventory WHERE pharmacy_id = ?", (pharmacy_id,)))
        mongo.mirror_alerts(
            db.rows("SELECT * FROM alert WHERE pharmacy_id = ?", (pharmacy_id,)))
        mongo.mirror_imports(
            db.rows("SELECT * FROM import_run WHERE id = ?", (run_id,)))
    except Exception:
        pass
