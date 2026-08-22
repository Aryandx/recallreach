"""
Three-signal batch matching with an explicit uncertainty policy.

Round 1 review asked for two things this module has to answer directly:
    "report matching precision/recall, false positives caused by fuzzy name matching"
    "add a clear policy for uncertain matches and manual confirmation before
     quarantine/escalation"

The design that follows exists because of a specific failure mode. Batch numbers
in Indian pharma are not globally unique. Values like "001", "A-1", "T-12"
recur across unrelated manufacturers. Matching on batch number alone therefore
produces confident-looking nonsense: the shelf holds Paracetamol batch 001 and
CDSCO failed a Cough Syrup batch 001, and a naive matcher flags the Paracetamol.

So no single signal is ever sufficient. A match needs the batch code AND
corroboration from the product name or the manufacturer. Short batch codes -
the ones most likely to collide - are held to a stricter standard.

Nothing here ever acts on its own. The band decides how a candidate is
presented to the pharmacist; the pharmacist decides what happens to the stock.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, asdict

from rapidfuzz import fuzz, process

from normalize import compare_key, clean_batch

# --- decision policy --------------------------------------------------------

BAND_AUTO = "AUTO"        # strong evidence - surfaced as an actionable alert
BAND_REVIEW = "REVIEW"    # plausible - surfaced, but flagged "confirm before acting"
BAND_REJECT = "REJECT"    # too weak - never shown, counted only in diagnostics

AUTO_THRESHOLD = 0.90
REVIEW_THRESHOLD = 0.75

# A batch code shorter than this is too generic to carry the match on its own.
SHORT_BATCH_LEN = 5

# Signal weights. Batch dominates, but cannot reach the AUTO band unaided:
# 0.60 alone is below REVIEW_THRESHOLD by construction.
W_BATCH = 0.60
W_PRODUCT = 0.25
W_MANUFACTURER = 0.15


@dataclass
class MatchCandidate:
    inventory_id: int
    nsq_uid: str
    batch_score: float
    product_score: float
    manufacturer_score: float
    score: float
    band: str
    reasons: list[str]

    def to_dict(self) -> dict:
        return asdict(self)


def _ratio(a: str, b: str) -> float:
    """Token-set ratio: order-insensitive, tolerant of extra descriptive words."""
    if not a or not b:
        return 0.0
    return fuzz.token_set_ratio(a, b) / 100.0


def _batch_similarity(a: str, b: str) -> float:
    """
    Batch codes are compared character-wise, not token-wise. A transposed or
    dropped character is a plausible transcription error; a different code is
    a different batch.
    """
    if not a or not b:
        return 0.0
    if a == b:
        return 1.0
    return fuzz.ratio(a, b) / 100.0


def _digits(text: str) -> str:
    return re.sub(r"\D", "", text or "")


def score_pair(inv_batch: str, inv_product: str, inv_manufacturer: str,
               nsq_batch: str, nsq_product: str, nsq_manufacturer: str
               ) -> MatchCandidate | None:
    """
    Score one inventory item against one NSQ record.
    Returns None when the pair is not worth reporting at all.
    """
    reasons: list[str] = []

    b = _batch_similarity(inv_batch, nsq_batch)
    if b < 0.85:
        # Different batch code. Nothing else can rescue it - we are matching
        # batches, not products. A product-level match would flag every box of
        # Paracetamol in India whenever one batch failed.
        return None

    p = _ratio(inv_product, nsq_product)
    m = _ratio(inv_manufacturer, nsq_manufacturer)

    if b == 1.0:
        reasons.append("Batch code identical")
    else:
        reasons.append(f"Batch code {b:.0%} similar - possible transcription difference")

    # Corroboration requirement. Batch alone never clears REVIEW.
    corroboration = max(p, m)
    if corroboration < 0.45:
        # Same code, unrelated product and unrelated firm. This is the
        # collision case - almost always a coincidence, not a real hit.
        return None

    if p >= 0.80:
        reasons.append("Product name matches")
    elif p >= 0.45:
        reasons.append(f"Product name partially matches ({p:.0%})")
    else:
        reasons.append(f"Product name differs ({p:.0%}) - verify before acting")

    if m >= 0.80:
        reasons.append("Manufacturer matches")
    elif m >= 0.45:
        reasons.append(f"Manufacturer partially matches ({m:.0%})")

    score = W_BATCH * b + W_PRODUCT * p + W_MANUFACTURER * m

    # Short, generic batch codes are the dominant false-positive source, so they
    # are demoted unless the product name independently agrees.
    short = len(inv_batch) < SHORT_BATCH_LEN or _digits(inv_batch) == inv_batch
    if short and p < 0.80:
        score = min(score, REVIEW_THRESHOLD + 0.05)
        reasons.append("Short/numeric batch code - held for confirmation")

    if score >= AUTO_THRESHOLD:
        band = BAND_AUTO
    elif score >= REVIEW_THRESHOLD:
        band = BAND_REVIEW
    else:
        band = BAND_REJECT

    return MatchCandidate(
        inventory_id=-1, nsq_uid="",
        batch_score=round(b, 4), product_score=round(p, 4),
        manufacturer_score=round(m, 4), score=round(score, 4),
        band=band, reasons=reasons,
    )


class Matcher:
    """
    Indexes the NSQ feed once, then screens inventory against it.

    Exact batch equality is an O(1) dictionary hit. Only inventory whose batch
    code finds no exact match pays for a fuzzy scan, and that scan runs inside
    rapidfuzz's C extension rather than a Python loop. Screening a 500-item
    shelf against the full national feed is therefore sub-second, which is what
    makes re-checking every pharmacy on every publication practical.
    """

    def __init__(self, nsq_records: list):
        # Records whose batch column held a placeholder are excluded from the
        # index entirely. They remain in the feed for browsing, but they cannot
        # identify a batch, so allowing them to match would generate confident
        # nonsense rather than findings.
        self.records = [r for r in nsq_records if getattr(r, "matchable", True)]
        self.skipped_unmatchable = len(nsq_records) - len(self.records)
        self.by_batch: dict[str, list] = {}
        for rec in self.records:
            self.by_batch.setdefault(rec.batch_key, []).append(rec)
        self.batch_keys = list(self.by_batch.keys())

    def screen_item(self, inv_id: int, batch_no: str, product: str,
                    manufacturer: str, fuzzy_batch: bool = True
                    ) -> list[MatchCandidate]:
        inv_batch = clean_batch(batch_no)
        inv_product = compare_key(product)
        inv_mfr = compare_key(manufacturer)
        if not inv_batch:
            return []

        candidates: list = []
        # 1. Exact batch code hits.
        candidates.extend(self.by_batch.get(inv_batch, []))

        # 2. Near-miss batch codes, to survive a transcription slip. Skipped for
        #    very short codes, where "A-1" is within edit distance of far too
        #    many unrelated codes to be informative.
        if fuzzy_batch and len(inv_batch) >= SHORT_BATCH_LEN:
            near = process.extract(inv_batch, self.batch_keys,
                                   scorer=fuzz.ratio, score_cutoff=88, limit=6)
            for key, _score, _idx in near:
                if key != inv_batch:
                    candidates.extend(self.by_batch[key])

        out: list[MatchCandidate] = []
        for rec in candidates:
            cand = score_pair(inv_batch, inv_product, inv_mfr,
                              rec.batch_key, rec.product_key, rec.manufacturer_key)
            if cand is None or cand.band == BAND_REJECT:
                continue
            cand.inventory_id = inv_id
            cand.nsq_uid = rec.uid()
            out.append(cand)

        out.sort(key=lambda c: c.score, reverse=True)
        return out

    def screen_inventory(self, items: list[dict]) -> list[MatchCandidate]:
        """items: [{id, batch_no, product_name, manufacturer}, ...]"""
        results: list[MatchCandidate] = []
        for item in items:
            results.extend(self.screen_item(
                item["id"], item.get("batch_no", ""),
                item.get("product_name", ""), item.get("manufacturer", ""),
            ))
        return results
