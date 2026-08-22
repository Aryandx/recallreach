"""
Matching accuracy harness.

Round 1 review: "report matching precision/recall, false positives caused by
fuzzy name matching".

To report precision and recall honestly you need labelled data - a set of shelf
items where the correct answer is known in advance. Real pharmacy inventory does
not arrive labelled, so we construct the label set from the feed itself and make
the construction explicit rather than hiding it.

Five populations, each testing a different failure mode:

  TP_EXACT    real NSQ batch, transcribed exactly        -> must be caught
  TP_NOISY    real NSQ batch with a transcription slip   -> must still be caught
  TN_CLEAN    batch code that appears nowhere in the feed -> must stay silent
  TN_COLLIDE  NSQ batch code, but a different product
              from a different firm                      -> must NOT be flagged
  TN_PRODUCT  product that IS in the feed, but a batch
              the regulator never failed                 -> must NOT be flagged

TN_COLLIDE and TN_PRODUCT are the ones that matter. Any matcher scores well
without them; they are what separates a real result from a flattering one.
"""

from __future__ import annotations

import random
import re
from dataclasses import dataclass

from matcher import Matcher, BAND_AUTO, BAND_REVIEW


@dataclass
class LabelledItem:
    id: int
    batch_no: str
    product_name: str
    manufacturer: str
    population: str
    should_match: bool
    expect_uid: str | None = None


def _corrupt(batch: str, rng: random.Random) -> str:
    """Apply one plausible human transcription error to a batch code."""
    if len(batch) < 4:
        return batch
    i = rng.randrange(len(batch) - 1)
    mode = rng.choice(("transpose", "drop", "case", "space"))
    if mode == "transpose":
        return batch[:i] + batch[i + 1] + batch[i] + batch[i + 2:]
    if mode == "drop":
        return batch[:i] + batch[i + 1:]
    if mode == "case":
        return batch.lower()
    return batch[:i] + " " + batch[i:]


def build_labelled_set(records: list, n_per_group: int = 40,
                       seed: int = 20260822) -> list[LabelledItem]:
    rng = random.Random(seed)
    # Positives must be drawn only from records that are matchable in the first
    # place. Records whose batch column held a placeholder ("Not applicable")
    # can never be matched by design, so including them as expected-positives
    # would score the matcher down for correctly refusing to invent a link -
    # measuring the guard as though it were a defect.
    usable = [r for r in records
              if getattr(r, "matchable", True) and len(r.batch_key) >= 5 and r.product_name]
    rng.shuffle(usable)

    items: list[LabelledItem] = []
    nid = 0

    def add(**kw):
        nonlocal nid
        nid += 1
        items.append(LabelledItem(id=nid, **kw))

    # --- true positives, clean transcription
    for rec in usable[:n_per_group]:
        add(batch_no=rec.batch_no, product_name=rec.product_name,
            manufacturer=rec.manufacturer, population="TP_EXACT",
            should_match=True, expect_uid=rec.uid())

    # --- true positives, noisy transcription
    for rec in usable[n_per_group:n_per_group * 2]:
        add(batch_no=_corrupt(rec.batch_key, rng), product_name=rec.product_name,
            manufacturer=rec.manufacturer, population="TP_NOISY",
            should_match=True, expect_uid=rec.uid())

    # --- true negatives, batch code absent from the feed
    known = {r.batch_key for r in records}
    made = 0
    while made < n_per_group:
        cand = f"NG{rng.randrange(10**6):06d}X"
        if cand in known:
            continue
        donor = usable[rng.randrange(len(usable))]
        add(batch_no=cand, product_name=donor.product_name,
            manufacturer=donor.manufacturer, population="TN_CLEAN",
            should_match=False)
        made += 1

    # --- true negatives, batch code collision across unrelated products
    # Take a real failed batch code, but attach it to a clearly different
    # product from a different firm. This is the coincidence case.
    for rec in usable[n_per_group * 2:n_per_group * 3]:
        other = usable[rng.randrange(len(usable))]
        tries = 0
        while (other.product_key == rec.product_key
               or _shares_word(other.product_key, rec.product_key)) and tries < 25:
            other = usable[rng.randrange(len(usable))]
            tries += 1
        add(batch_no=rec.batch_no, product_name=other.product_name,
            manufacturer=other.manufacturer, population="TN_COLLIDE",
            should_match=False)

    # --- true negatives, right product but a batch that never failed
    for rec in usable[n_per_group * 3:n_per_group * 4]:
        fake = f"{rec.batch_key[:2]}{rng.randrange(10**5):05d}ZZ"
        if fake in known:
            continue
        add(batch_no=fake, product_name=rec.product_name,
            manufacturer=rec.manufacturer, population="TN_PRODUCT",
            should_match=False)

    return items


def _shares_word(a: str, b: str) -> bool:
    wa = {w for w in a.split() if len(w) > 3}
    wb = {w for w in b.split() if len(w) > 3}
    return bool(wa & wb)


def evaluate(records: list, items: list[LabelledItem] | None = None,
             n_per_group: int = 40) -> dict:
    items = items or build_labelled_set(records, n_per_group)
    matcher = Matcher(records)

    tp = fp = tn = fn = 0
    # Tracked separately: how the matcher performs if you look only at the AUTO
    # band. This is the number that matters for safety, because AUTO is the band
    # presented as a confident finding. Anything landing in REVIEW is shown to
    # the pharmacist with an explicit "confirm before acting" state.
    tp_auto = fp_auto = fn_auto = 0
    per_pop: dict[str, dict] = {}
    false_positives: list[dict] = []
    false_negatives: list[dict] = []
    review_count = 0

    for item in items:
        cands = matcher.screen_item(item.id, item.batch_no,
                                    item.product_name, item.manufacturer)
        # An alert is raised for anything in AUTO or REVIEW. REVIEW still
        # reaches the pharmacist - it is simply labelled as needing confirmation
        # - so for accuracy accounting it counts as a positive.
        raised = [c for c in cands if c.band in (BAND_AUTO, BAND_REVIEW)]
        flagged = bool(raised)
        review_count += sum(1 for c in raised if c.band == BAND_REVIEW)

        auto_flagged = any(c.band == BAND_AUTO for c in cands)
        if item.should_match and auto_flagged:
            tp_auto += 1
        elif item.should_match and not auto_flagged:
            fn_auto += 1
        elif not item.should_match and auto_flagged:
            fp_auto += 1

        bucket = per_pop.setdefault(item.population,
                                    {"n": 0, "flagged": 0, "correct": 0})
        bucket["n"] += 1
        bucket["flagged"] += int(flagged)
        bucket["correct"] += int(flagged == item.should_match)

        if item.should_match and flagged:
            tp += 1
        elif item.should_match and not flagged:
            fn += 1
            false_negatives.append({
                "population": item.population, "batch": item.batch_no,
                "product": item.product_name[:60],
            })
        elif not item.should_match and flagged:
            fp += 1
            best = raised[0]
            false_positives.append({
                "population": item.population, "batch": item.batch_no,
                "product": item.product_name[:60],
                "score": best.score, "band": best.band,
                "reasons": best.reasons,
            })
        else:
            tn += 1

    precision = tp / (tp + fp) if (tp + fp) else 0.0
    recall = tp / (tp + fn) if (tp + fn) else 0.0
    f1 = 2 * precision * recall / (precision + recall) if (precision + recall) else 0.0

    precision_auto = tp_auto / (tp_auto + fp_auto) if (tp_auto + fp_auto) else 0.0
    recall_auto = tp_auto / (tp_auto + fn_auto) if (tp_auto + fn_auto) else 0.0

    return {
        "n_items": len(items),
        "confusion": {"tp": tp, "fp": fp, "tn": tn, "fn": fn},
        "precision": round(precision, 4),
        "recall": round(recall, 4),
        "f1": round(f1, 4),
        "false_positive_rate": round(fp / (fp + tn), 4) if (fp + tn) else 0.0,
        "review_band_alerts": review_count,
        # AUTO band in isolation - the confident-finding population.
        "auto_band": {
            "precision": round(precision_auto, 4),
            "recall": round(recall_auto, 4),
            "tp": tp_auto, "fp": fp_auto, "fn": fn_auto,
        },
        "per_population": per_pop,
        "false_positives": false_positives[:10],
        "false_negatives": false_negatives[:10],
    }


if __name__ == "__main__":
    import json
    import sys
    from pathlib import Path

    sys.path.insert(0, str(Path(__file__).parent))
    from normalize import normalise_all

    raw = json.loads(Path("data/cdsco_raw.json").read_text(encoding="utf-8"))
    recs, _ = normalise_all(raw["records"])
    result = evaluate(recs)

    print(f"Labelled items : {result['n_items']}")
    print(f"Confusion      : {result['confusion']}")
    print(f"Precision      : {result['precision']:.1%}")
    print(f"Recall         : {result['recall']:.1%}")
    print(f"F1             : {result['f1']:.3f}")
    print(f"False pos rate : {result['false_positive_rate']:.1%}")
    ab = result["auto_band"]
    print(f"\nAUTO band only : precision {ab['precision']:.1%}  "
          f"recall {ab['recall']:.1%}  (tp={ab['tp']} fp={ab['fp']} fn={ab['fn']})")
    print(f"REVIEW alerts  : {result['review_band_alerts']} "
          f"(shown, but require pharmacist confirmation)")
    print("\nPer population:")
    for pop, st in sorted(result["per_population"].items()):
        print(f"  {pop:12s} n={st['n']:3d} flagged={st['flagged']:3d} "
              f"correct={st['correct']:3d} ({st['correct']/st['n']:.0%})")
    if result["false_positives"]:
        print("\nFalse positives:")
        for fp in result["false_positives"][:5]:
            print(f"  [{fp['population']}] {fp['batch']} {fp['product'][:40]} "
                  f"score={fp['score']:.2f} band={fp['band']}")
            for r in fp["reasons"]:
                print(f"      - {r}")
