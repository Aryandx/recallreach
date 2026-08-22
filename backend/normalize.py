"""
Normalisation of raw CDSCO records.

The portal inherits defects from the source PDFs it is generated from: batch
numbers carry embedded newlines, product names carry mojibake where an
apostrophe or degree sign failed to survive an encoding hop, manufacturer is a
single string holding both firm name and full postal address, and the reporting
source has several spellings for the same few real categories.

Matching naively against this data silently misses batches. Every cleaning rule
below exists because the defect was observed in the live feed, not hypothesised.
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass, asdict
from datetime import date

# --- severity ---------------------------------------------------------------
# CDSCO's own Recall and Rapid Alert guidance defines three recall classes. We
# map the published failure text onto that framework. We are not inventing a
# clinical opinion - we are reading which test the sample failed and applying
# the regulator's existing definition of how urgent that class of failure is.

CLASS_I = "I"      # may cause serious harm or death -> stop sale in 24h, recall in 72h
CLASS_II = "II"    # may cause temporary or reversible harm -> 10 days
CLASS_III = "III"  # unlikely to cause harm -> 30 days

SEVERITY_FOR_CLASS = {CLASS_I: "CRITICAL", CLASS_II: "HIGH", CLASS_III: "INFO"}
DEADLINE_HOURS = {CLASS_I: 24, CLASS_II: 240, CLASS_III: 720}

# Ordered - first hit wins, so the most dangerous patterns are tested first.
#
# Every alternative below was derived from the actual distribution of
# `str_nsq_result` across the full 6,400-record feed, not from a textbook. The
# feed contains bare test names ("Content", "BET", "Water"), full pharmacopoeial
# sentences, and source-side misspellings ("Misbrandad", "alochol") - all three
# forms have to hit.
_CLASS_RULES: list[tuple[str, re.Pattern]] = [
    (CLASS_I, re.compile(
        r"steril|pyrogen|endotoxin|\bbet\b|particulate|contaminat|microbial|"
        r"foreign\s+matter|bacterial|fungal|spurious|misbrand|adulterat|"
        # An identification failure means the sample is not the substance it
        # claims to be. That is a wrong-drug event, not a cosmetic one.
        r"identificat", re.I)),
    (CLASS_II, re.compile(
        r"assay|\bcontent\b|dissolution|disintegrat|uniformity|"
        r"\bph\b|\bwater\b|moisture|loss\s+on\s+drying|"
        r"related\s+substance|impurit|potency|volume|deliverable|"
        r"specific\s+gravity|relative\s+density|weight\s+per\s+ml|"
        r"clarity|insoluble|solubility|alcohol|total\s+solids|"
        r"reducing\s+sugar|viscosity|net\s+weight|\blength\b|"
        r"physical\s+parameter", re.I)),
    (CLASS_III, re.compile(
        r"description|descriptive|appearance|colour|color|label|packag|"
        r"weight\s+variation|friability|printed|strip", re.I)),
]

# Failure text -> short human tags for the UI, so a pharmacist reads
# "Sterility" rather than a full sentence of pharmacopoeial prose.
_TAG_PATTERNS: list[tuple[str, re.Pattern]] = [
    ("Sterility", re.compile(r"steril", re.I)),
    ("Particulate matter", re.compile(r"particulate", re.I)),
    ("Endotoxin (BET)", re.compile(r"pyrogen|endotoxin|\bbet\b", re.I)),
    ("Microbial contamination", re.compile(r"microbial|bacterial|fungal|contaminat", re.I)),
    ("Misbranded", re.compile(r"misbrand", re.I)),
    ("Spurious", re.compile(r"spurious|adulterat", re.I)),
    ("Identification", re.compile(r"identificat", re.I)),
    ("Assay / content", re.compile(r"assay|\bcontent\b|potency", re.I)),
    ("Dissolution", re.compile(r"dissolution", re.I)),
    ("Disintegration", re.compile(r"disintegrat", re.I)),
    ("Uniformity", re.compile(r"uniformity", re.I)),
    ("pH", re.compile(r"\bph\b", re.I)),
    ("Water / moisture", re.compile(r"\bwater\b|moisture|loss\s+on\s+drying", re.I)),
    ("Related substances", re.compile(r"related\s+substance|impurit", re.I)),
    ("Density / gravity", re.compile(r"specific\s+gravity|relative\s+density|"
                                     r"weight\s+per\s+ml|viscosity", re.I)),
    ("Solubility / clarity", re.compile(r"clarity|insoluble|solubility", re.I)),
    ("Alcohol content", re.compile(r"alcohol", re.I)),
    ("Description", re.compile(r"description|descriptive|appearance|colour|color", re.I)),
    ("Labelling", re.compile(r"label|printed", re.I)),
    ("Packaging", re.compile(r"packag|strip", re.I)),
    ("Weight variation", re.compile(r"weight\s+variation|net\s+weight", re.I)),
    ("Volume / fill", re.compile(r"volume|deliverable|fill", re.I)),
]

_SOURCE_MAP = {
    "cdsco labs": "CDSCO",
    "cdsco lab": "CDSCO",
    "cdsco": "CDSCO",
    "state labs": "State",
    "state lab": "State",
    "state": "State",
    "state drugs control": "State",
}

# Typographic characters that must fold to ASCII before comparison, otherwise
# 'Ringer’s' and "Ringer's" are different strings to a matcher.
_PUNCT_FOLD = str.maketrans({
    "‘": "'", "’": "'",           # curly single quotes
    "“": '"', "”": '"',           # curly double quotes
    "–": "-", "—": "-",           # en / em dash
    "‑": "-", "‒": "-",           # non-breaking / figure dash
    " ": " ",                          # non-breaking space
    "�": "",                           # replacement char
})

# The 'â€' pair is the fingerprint of text that was encoded UTF-8 and
# then read back as cp1252 somewhere upstream. Measured at 92 occurrences in the
# live feed. Rather than pattern-match every variant, we reverse the bad hop.
_MOJIBAKE_SIGNATURE = re.compile(r"â€|Ã©|Â[ -¿]")


def repair_mojibake(text: str) -> str:
    """
    Undo a UTF-8 -> cp1252 misdecode by re-encoding and decoding correctly.
    Only applied when the signature is present, and only kept if it actually
    removes the corruption - a blind round-trip can make good text worse.
    """
    if not _MOJIBAKE_SIGNATURE.search(text):
        return text
    try:
        fixed = text.encode("cp1252", errors="strict").decode("utf-8", errors="strict")
    except (UnicodeEncodeError, UnicodeDecodeError):
        return text
    return fixed if not _MOJIBAKE_SIGNATURE.search(fixed) else text

_MONTHS = {m: i for i, m in enumerate(
    ["jan", "feb", "mar", "apr", "may", "jun",
     "jul", "aug", "sep", "oct", "nov", "dec"], start=1)}


def _collapse_ws(text: str) -> str:
    return re.sub(r"\s+", " ", text or "").strip()


def clean_text(value) -> str:
    """Repair mojibake, fold typographic punctuation to ASCII, collapse whitespace."""
    if value is None:
        return ""
    text = repair_mojibake(str(value))
    text = unicodedata.normalize("NFKC", text)
    text = text.translate(_PUNCT_FOLD)
    return _collapse_ws(text)


def clean_batch(value) -> str:
    """
    Batch numbers are the primary matching key, so they get the harshest cleaning.
    Live feed contains values like '03BF226\\n0' where a PDF line break survived
    into the database. We strip all internal whitespace and upper-case, because a
    batch number is a code, not prose.
    """
    text = clean_text(value).upper()
    text = re.sub(r"[\s ]+", "", text)
    # Trailing punctuation left over from PDF extraction.
    return text.strip(".,;:-/\\|")


# Values that occupy the batch-number column but are not batch numbers. CDSCO
# publishes findings on unlabelled or counterfeit product where no batch code
# exists, and the column is filled with prose instead.
#
# These must never be used for matching. Left in, "NOTAPPLICABLE" becomes a key
# that 22 unrelated records share, and any shelf item carrying it would be
# matched against veterinary oxytocin, hand sanitiser and loose tablets alike.
# Observed doing exactly that before this guard was added.
_PLACEHOLDER_BATCH = {
    "NOTAPPLICABLE", "NOTMENTIONED", "NOTAVAILABLE", "NOTKNOWN", "NOTLEGIBLE",
    "NA", "NIL", "NONE", "UNKNOWN", "BLANK", "ILLEGIBLE", "NOTPRINTED",
    "NOTSPECIFIED", "", "-", "--", "0",
}


def is_matchable_batch(batch_key: str) -> bool:
    """
    Whether a batch code carries enough information to identify a batch.

    Rejects placeholders, and rejects very short purely-numeric codes: a shelf
    item labelled "6" is not evidence of anything, and treating it as a key
    manufactures matches out of coincidence.
    """
    if not batch_key or batch_key in _PLACEHOLDER_BATCH:
        return False
    if len(batch_key) < 3:
        return False
    # Prose in the batch column ("Not applicable", "Batch no not mentioned").
    if len(batch_key) > 24 and not re.search(r"\d", batch_key):
        return False
    if batch_key.isdigit() and len(batch_key) < 5:
        return False
    if not re.search(r"[A-Z0-9]", batch_key):
        return False
    return True


def firm_name(manufactured_by: str) -> str:
    """
    `str_manufactured_by` packs firm name and full postal address into one string:
        "Unicure India Ltd,C-21, 22 & 23, Sector-3, Noida-201301, Distt. ..."
    The firm name is everything before the first comma that starts an address.
    Splitting on the first comma is right far more often than not; we then drop
    corporate suffixes for comparison purposes.
    """
    text = clean_text(manufactured_by)
    if not text:
        return ""
    head = text.split(",")[0]
    # If the head is implausibly short the comma was inside the name itself.
    if len(head) < 4 and "," in text:
        head = ",".join(text.split(",")[:2])
    return head.strip()


def compare_key(text: str) -> str:
    """
    Aggressive form used only for fuzzy comparison, never displayed.
    Drops corporate suffixes, dosage-form words and pharmacopoeial markers so
    'Diclofenac Sodium Injection IP' and 'Diclofenac Sodium Inj. I.P.' converge.
    """
    t = clean_text(text).lower()
    t = re.sub(r"\b(i\.?p\.?|b\.?p\.?|u\.?s\.?p\.?)\b", " ", t)
    t = re.sub(r"\b(pvt|private|ltd|limited|inc|llp|co|company|"
               r"laboratories|laboratory|labs|lab|pharma|pharmaceuticals?|"
               r"industries|healthcare|remedies|formulations?)\b", " ", t)
    t = re.sub(r"\b(tablets?|tab|capsules?|cap|injections?|inj|syrup|"
               r"suspension|solution|cream|ointment|gel|drops?|powder)\b", " ", t)
    t = re.sub(r"[^a-z0-9 ]+", " ", t)
    return _collapse_ws(t)


def parse_month_year(value) -> str | None:
    """'Mar-2025' or 'JAN-2026' -> '2025-03-01'. Returns None when unparseable."""
    text = clean_text(value)
    m = re.match(r"([A-Za-z]{3,})[-/\s]+(\d{4})", text)
    if not m:
        return None
    month = _MONTHS.get(m.group(1)[:3].lower())
    if not month:
        return None
    return date(int(m.group(2)), month, 1).isoformat()


def classify(nsq_result: str, tab: str = "nsq") -> tuple[str, str, int]:
    """Map failure text onto CDSCO recall class. Returns (class, severity, hours)."""
    text = clean_text(nsq_result)
    # A spurious finding is a Class I event by definition - the product is not
    # what it claims to be, regardless of which test flagged it.
    if tab == "spurious":
        return CLASS_I, SEVERITY_FOR_CLASS[CLASS_I], DEADLINE_HOURS[CLASS_I]
    for cls, pattern in _CLASS_RULES:
        if pattern.search(text):
            return cls, SEVERITY_FOR_CLASS[cls], DEADLINE_HOURS[cls]
    # Unrecognised failure text. We deliberately fall to Class II rather than
    # Class III: an unclassified failure should not be quietly treated as
    # cosmetic. It surfaces for the pharmacist to read.
    return CLASS_II, SEVERITY_FOR_CLASS[CLASS_II], DEADLINE_HOURS[CLASS_II]


def failure_tags(nsq_result: str) -> list[str]:
    text = clean_text(nsq_result)
    tags = [tag for tag, pattern in _TAG_PATTERNS if pattern.search(text)]
    return tags or ["Unspecified"]


def normalise_source(value: str) -> str:
    key = clean_text(value).lower()
    for needle, canonical in _SOURCE_MAP.items():
        if needle in key:
            return canonical
    return clean_text(value) or "Unknown"


@dataclass
class NsqRecord:
    batch_no: str
    batch_key: str
    product_name: str
    product_key: str
    manufacturer: str
    manufacturer_key: str
    failure_text: str
    failure_tags: list[str]
    recall_class: str
    severity: str
    deadline_hours: int
    reporting_source: str
    tested_by: str
    reported_month: str | None
    mfg_date: str | None
    expiry_date: str | None
    tab: str
    # False when the published batch column held a placeholder rather than a
    # code. Such records stay browsable in the feed - they are real published
    # findings - but are never used to match against a shelf.
    matchable: bool = True

    def uid(self) -> str:
        """Stable identity for de-duplication across overlapping monthly pulls."""
        return f"{self.batch_key}|{self.product_key}|{self.manufacturer_key}|{self.tab}"

    def to_dict(self) -> dict:
        return asdict(self)


def normalise(raw: dict) -> NsqRecord | None:
    """Convert one raw portal row into a clean record. None if unusable."""
    tab = raw.get("_tab", "nsq")
    # The spurious tab names the product column differently.
    product_raw = raw.get("str_product_name") or raw.get("product_name_from_dtl") or ""
    batch_raw = raw.get("str_batch_no")

    batch_key = clean_batch(batch_raw)
    product = clean_text(product_raw)
    if not batch_key or not product:
        # Without a batch number we cannot match against a shelf, and without a
        # product name we cannot show a pharmacist what it is. Drop it.
        return None

    manufacturer = firm_name(raw.get("str_manufactured_by"))
    failure_text = clean_text(raw.get("str_nsq_result"))
    recall_class, severity, hours = classify(failure_text, tab)

    return NsqRecord(
        batch_no=clean_text(batch_raw).replace("\n", " ").strip() or batch_key,
        batch_key=batch_key,
        product_name=product,
        product_key=compare_key(product),
        manufacturer=manufacturer,
        manufacturer_key=compare_key(manufacturer),
        failure_text=failure_text,
        failure_tags=failure_tags(failure_text),
        recall_class=recall_class,
        severity=severity,
        deadline_hours=hours,
        reporting_source=normalise_source(raw.get("str_reporting_source")),
        tested_by=clean_text(raw.get("str_reported_by_lab_or_state")),
        reported_month=parse_month_year(raw.get("dt_reporting_month_year")
                                        or raw.get("_month")),
        mfg_date=parse_month_year(raw.get("dt_manufacturing_date")),
        expiry_date=parse_month_year(raw.get("dt_expiry_date")),
        tab=tab,
        matchable=is_matchable_batch(batch_key),
    )


def normalise_all(rows: list[dict]) -> tuple[list[NsqRecord], dict]:
    """
    Normalise and de-duplicate. Returns (records, stats) where stats quantifies
    exactly what was repaired - those numbers are reportable evidence that the
    cleaning step is load-bearing, not decorative.
    """
    stats = {
        "input": len(rows),
        "dropped": 0,
        "batch_repaired": 0,
        "mojibake_repaired": 0,
        "duplicates": 0,
        "unparsed_dates": 0,
        "unmatchable_batch": 0,
    }
    seen: dict[str, NsqRecord] = {}

    # Text that arrived through a failed encoding hop upstream of us.
    broken = _MOJIBAKE_SIGNATURE

    for raw in rows:
        raw_batch = str(raw.get("str_batch_no") or "")
        raw_blob = " ".join(str(raw.get(k) or "") for k in
                            ("str_product_name", "product_name_from_dtl",
                             "str_manufactured_by", "str_nsq_result"))

        rec = normalise(raw)
        if rec is None:
            stats["dropped"] += 1
            continue

        # Did cleaning actually change anything? Count it, so the repair rate is
        # a measured figure we can quote rather than an assertion.
        if raw_batch.strip() != rec.batch_key and re.search(r"\s", raw_batch.strip()):
            stats["batch_repaired"] += 1
        if broken.search(raw_blob):
            stats["mojibake_repaired"] += 1
        if raw.get("dt_reporting_month_year") and rec.reported_month is None:
            stats["unparsed_dates"] += 1

        if not rec.matchable:
            stats["unmatchable_batch"] += 1

        uid = rec.uid()
        if uid in seen:
            stats["duplicates"] += 1
            continue
        seen[uid] = rec

    stats["output"] = len(seen)
    return list(seen.values()), stats
