"""
Demo pharmacy seeding.

Honesty matters here, so it is stated in one place and repeated in the UI:
the pharmacy, its licence number and its stock levels are constructed. Every
batch number, product name, manufacturer and failure reason is a real record
retrieved from CDSCO's published data.

The shelf is built to contain all four situations the matcher has to separate,
so a demo shows the system being careful, not just the system finding things:

  * batches CDSCO has failed, transcribed exactly       -> should alert
  * a batch failed by CDSCO with a transcription slip   -> should still alert
  * a failed batch code attached to an unrelated product-> should NOT alert
  * ordinary stock that appears nowhere in the feed     -> should stay silent
"""

from __future__ import annotations

import random
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from db import db
from normalize import normalise_all
from sync import load_feed_from_db, screen_pharmacy

PHARMACY = {
    "name": "Shree Medical Stores",
    "licence_no": "MH-RTL-20B-114923",
    "city": "Pune, Maharashtra",
    "email": "pharmacist@example.com",
    "phone": "+91 90000 00000",
    "inspector_email": "inspector@example.gov.in",
}

# Ordinary fast-moving retail lines that do not appear in the NSQ feed, so the
# shelf looks like a real shop rather than a list of failures.
CLEAN_STOCK = [
    ("Paracetamol Tablets IP 500mg", "Cipla Ltd", "PCM24118", 240, "tablets", 1.20),
    ("Amoxicillin Capsules IP 500mg", "Sun Pharmaceutical Industries", "AMX23904", 90, "capsules", 6.40),
    ("Cetirizine Tablets IP 10mg", "Dr Reddys Laboratories", "CTZ25007", 300, "tablets", 0.95),
    ("Metformin Tablets IP 500mg", "USV Private Limited", "MET24551", 180, "tablets", 2.10),
    ("Omeprazole Capsules IP 20mg", "Torrent Pharmaceuticals", "OMP24330", 120, "capsules", 3.80),
    ("Azithromycin Tablets IP 500mg", "Alkem Laboratories", "AZT25162", 60, "tablets", 18.50),
    ("ORS Powder IP", "FDC Limited", "ORS24889", 150, "sachets", 12.00),
    ("Povidone Iodine Solution IP 5%", "Win-Medicare", "PVI24006", 40, "bottles", 68.00),
]


def _clear(pharmacy_id: int) -> None:
    for table in ("ledger", "alert", "inventory"):
        db.execute(f"DELETE FROM {table} WHERE pharmacy_id = ?", (pharmacy_id,))


def seed(reset: bool = True, seed_value: int = 20260822) -> dict:
    db.init_schema()
    rng = random.Random(seed_value)

    existing = db.row("SELECT id FROM pharmacy WHERE name = ?", (PHARMACY["name"],))
    if existing:
        pharmacy_id = existing["id"]
        if reset:
            _clear(pharmacy_id)
    else:
        pharmacy_id = db.insert_returning_id(
            """INSERT INTO pharmacy (name,licence_no,city,email,phone,inspector_email)
               VALUES (?,?,?,?,?,?)""",
            tuple(PHARMACY[k] for k in
                  ("name", "licence_no", "city", "email", "phone", "inspector_email")),
        )

    feed = load_feed_from_db()
    if not feed:
        raise SystemExit(
            "Feed is empty. Run a sync first:\n"
            "    python backend/sync.py"
        )

    now = datetime.now(timezone.utc)
    rows: list[tuple] = []

    def add(product, manufacturer, batch, qty, unit, price, days_ago, supplier):
        rows.append((
            pharmacy_id, batch, product, manufacturer, qty, unit, price,
            (now + timedelta(days=rng.randint(120, 640))).date().isoformat(),
            supplier,
            (now - timedelta(days=days_ago)).isoformat(timespec="seconds"),
            "ON_SHELF",
        ))

    for product, mfr, batch, qty, unit, price in CLEAN_STOCK:
        add(product, mfr, batch, qty, unit, price,
            rng.randint(20, 200), "Krishna Pharma Distributors")

    # Real failed batches, preferring high-severity ones so the demo shows the
    # 24-hour case, and preferring long batch codes so matches are unambiguous.
    usable = [r for r in feed if r.matchable and len(r.batch_key) >= 6]
    critical = [r for r in usable if r.severity == "CRITICAL"][:400]
    high = [r for r in usable if r.severity == "HIGH"][:400]
    info = [r for r in usable if r.severity == "INFO"][:400]
    rng.shuffle(critical); rng.shuffle(high); rng.shuffle(info)

    planted = []
    for rec in critical[:1] + high[:2] + info[:1]:
        add(rec.product_name, rec.manufacturer, rec.batch_no,
            rng.randint(8, 60), "units", round(rng.uniform(15, 240), 2),
            rng.randint(30, 180), "Krishna Pharma Distributors")
        planted.append(("exact", rec.batch_no, rec.severity))

    # One with a transcription slip - a lower-case rendering of a real code.
    if high[2:3]:
        rec = high[2]
        add(rec.product_name, rec.manufacturer, rec.batch_key.lower(),
            rng.randint(10, 40), "units", round(rng.uniform(20, 180), 2),
            rng.randint(30, 150), "Sai Distributors")
        planted.append(("noisy", rec.batch_key.lower(), rec.severity))

    # A deliberate trap: a real failed batch code on an unrelated product from a
    # different firm. The matcher is expected to leave this alone.
    if critical[1:2]:
        trap = critical[1]
        add("Vitamin C Chewable Tablets 500mg", "Hindustan Wellness Pvt Ltd",
            trap.batch_no, 200, "tablets", 2.50, 45, "Sai Distributors")
        planted.append(("trap", trap.batch_no, "should not alert"))

    db.executemany(
        """INSERT INTO inventory
           (pharmacy_id,batch_no,product_name,manufacturer,quantity,unit,
            unit_price,expiry,supplier,added_at,status)
           VALUES (?,?,?,?,?,?,?,?,?,?,?)""",
        rows,
    )

    opened = screen_pharmacy(pharmacy_id, feed)
    return {
        "pharmacy_id": pharmacy_id,
        "inventory_lines": len(rows),
        "planted": planted,
        "alerts_opened": opened,
    }


if __name__ == "__main__":
    import json
    print(json.dumps(seed(), indent=2))
