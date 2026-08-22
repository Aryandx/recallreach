"""
Generate a realistic retail-pharmacy purchase register.

Shaped like a genuine billing-software export rather than a clean fixture:
title rows above the header, vendor-specific column names, mixed expiry
formats, blank spacer rows every so often, several batches per product line,
and a long tail of ordinary fast-moving generics.

Real CDSCO-failed batches are seeded in so alerts actually fire, together with
two collision traps and three malformed rows the importer must refuse.

    python samples/make_inventory.py
"""

from __future__ import annotations

import csv
import io
import random
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "backend"))

from sync import load_feed_from_db  # noqa: E402

rng = random.Random(9271)

MFR = [
    "Cipla Ltd", "Sun Pharmaceutical Industries Ltd", "Mankind Pharma Ltd",
    "Alkem Laboratories Ltd", "Torrent Pharmaceuticals Ltd", "Zydus Healthcare Ltd",
    "Dr Reddys Laboratories Ltd", "Lupin Ltd", "Glenmark Pharmaceuticals Ltd",
    "Intas Pharmaceuticals Ltd", "Micro Labs Ltd", "Aristo Pharmaceuticals Pvt Ltd",
    "USV Private Ltd", "Abbott India Ltd", "Emcure Pharmaceuticals Ltd",
    "Wockhardt Ltd", "Hetero Healthcare Ltd", "Macleods Pharmaceuticals Ltd",
    "Ipca Laboratories Ltd", "FDC Ltd", "Alembic Pharmaceuticals Ltd",
    "Ajanta Pharma Ltd", "Blue Cross Laboratories Ltd", "Indoco Remedies Ltd",
    "Unichem Laboratories Ltd", "Leeford Healthcare Ltd", "Corona Remedies Pvt Ltd",
    "JB Chemicals Ltd", "Eris Lifesciences Ltd", "Systopic Laboratories Pvt Ltd",
    "GlaxoSmithKline Pharmaceuticals Ltd", "Pfizer Ltd",
]

# brand, molecule, form, strength, mrp low, mrp high, pack
CATALOGUE = [
    ("Dolo", "Paracetamol", "Tablets", "650mg", 28, 34, "10 TAB"),
    ("Crocin Advance", "Paracetamol", "Tablets", "500mg", 22, 28, "15 TAB"),
    ("Calpol", "Paracetamol", "Suspension", "250mg/5ml", 68, 82, "60 ML"),
    ("Combiflam", "Ibuprofen + Paracetamol", "Tablets", "400+325mg", 42, 52, "10 TAB"),
    ("Brufen", "Ibuprofen", "Tablets", "400mg", 34, 44, "15 TAB"),
    ("Nimulid", "Nimesulide", "Tablets", "100mg", 38, 48, "10 TAB"),
    ("Zerodol SP", "Aceclofenac + Serratiopeptidase", "Tablets", "", 92, 118, "10 TAB"),
    ("Zerodol P", "Aceclofenac + Paracetamol", "Tablets", "", 78, 98, "10 TAB"),
    ("Hifenac P", "Aceclofenac + Paracetamol", "Tablets", "", 88, 108, "10 TAB"),
    ("Voveran", "Diclofenac Sodium", "Tablets", "50mg", 38, 48, "10 TAB"),
    ("Volini", "Diclofenac Diethylamine", "Gel", "1.16%", 118, 148, "30 GM"),
    ("Moov", "Diclofenac", "Cream", "1%", 96, 124, "30 GM"),
    ("Ultracet", "Tramadol + Paracetamol", "Tablets", "", 148, 178, "10 TAB"),
    ("Tramazac", "Tramadol", "Capsules", "50mg", 68, 88, "10 CAP"),
    ("Chymoral Forte", "Trypsin + Chymotrypsin", "Tablets", "", 178, 218, "10 TAB"),
    ("Augmentin", "Amoxicillin + Clavulanate", "Tablets", "625mg", 178, 224, "10 TAB"),
    ("Mox", "Amoxicillin", "Capsules", "500mg", 64, 82, "10 CAP"),
    ("Azithral", "Azithromycin", "Tablets", "500mg", 108, 138, "5 TAB"),
    ("Azee", "Azithromycin", "Tablets", "250mg", 78, 96, "6 TAB"),
    ("Taxim-O", "Cefixime", "Tablets", "200mg", 128, 164, "10 TAB"),
    ("Zifi", "Cefixime", "Tablets", "200mg", 134, 168, "10 TAB"),
    ("Cifran", "Ciprofloxacin", "Tablets", "500mg", 68, 88, "10 TAB"),
    ("Levoflox", "Levofloxacin", "Tablets", "500mg", 92, 118, "5 TAB"),
    ("Metrogyl", "Metronidazole", "Tablets", "400mg", 28, 38, "15 TAB"),
    ("Doxy-1", "Doxycycline", "Capsules", "100mg", 48, 62, "10 CAP"),
    ("Monocef", "Ceftriaxone", "Injection", "1gm", 78, 104, "1 VIAL"),
    ("Norflox TZ", "Norfloxacin + Tinidazole", "Tablets", "", 68, 88, "10 TAB"),
    ("Oflox OZ", "Ofloxacin + Ornidazole", "Tablets", "", 88, 112, "10 TAB"),
    ("Pan-D", "Pantoprazole + Domperidone", "Capsules", "40+30mg", 128, 158, "10 CAP"),
    ("Pan 40", "Pantoprazole", "Tablets", "40mg", 108, 134, "15 TAB"),
    ("Omez", "Omeprazole", "Capsules", "20mg", 62, 82, "10 CAP"),
    ("Sompraz", "Esomeprazole", "Tablets", "40mg", 148, 178, "15 TAB"),
    ("Rantac", "Ranitidine", "Tablets", "150mg", 24, 34, "10 TAB"),
    ("Aciloc", "Ranitidine", "Tablets", "150mg", 28, 38, "20 TAB"),
    ("Digene", "Antacid Gel", "Suspension", "", 108, 132, "200 ML"),
    ("Gelusil MPS", "Antacid", "Suspension", "", 96, 118, "200 ML"),
    ("Cyclopam", "Dicyclomine + Paracetamol", "Tablets", "", 46, 58, "10 TAB"),
    ("Meftal Spas", "Mefenamic Acid + Dicyclomine", "Tablets", "", 38, 48, "10 TAB"),
    ("Ondem", "Ondansetron", "Tablets", "4mg", 42, 54, "10 TAB"),
    ("Emeset", "Ondansetron", "Injection", "2mg/ml", 28, 38, "2 ML"),
    ("Perinorm", "Metoclopramide", "Tablets", "10mg", 18, 26, "10 TAB"),
    ("Glycomet", "Metformin", "Tablets", "500mg", 28, 38, "20 TAB"),
    ("Glycomet GP1", "Metformin + Glimepiride", "Tablets", "", 118, 148, "15 TAB"),
    ("Janumet", "Sitagliptin + Metformin", "Tablets", "50/500mg", 228, 278, "15 TAB"),
    ("Istamet", "Sitagliptin + Metformin", "Tablets", "", 248, 298, "15 TAB"),
    ("Amaryl", "Glimepiride", "Tablets", "2mg", 108, 134, "10 TAB"),
    ("Lantus", "Insulin Glargine", "Injection", "100IU", 784, 864, "3 ML"),
    ("Human Mixtard", "Insulin", "Injection", "30/70", 164, 204, "10 ML"),
    ("Telma 40", "Telmisartan", "Tablets", "40mg", 108, 138, "15 TAB"),
    ("Telma H", "Telmisartan + Hydrochlorothiazide", "Tablets", "", 128, 158, "15 TAB"),
    ("Amlong", "Amlodipine", "Tablets", "5mg", 42, 56, "15 TAB"),
    ("Stamlo", "Amlodipine", "Tablets", "5mg", 38, 52, "15 TAB"),
    ("Losar", "Losartan", "Tablets", "50mg", 68, 88, "15 TAB"),
    ("Met XL 25", "Metoprolol", "Tablets", "25mg", 58, 74, "15 TAB"),
    ("Concor", "Bisoprolol", "Tablets", "5mg", 118, 148, "10 TAB"),
    ("Ecosprin 75", "Aspirin", "Tablets", "75mg", 12, 18, "14 TAB"),
    ("Ecosprin AV", "Aspirin + Atorvastatin", "Capsules", "", 108, 138, "10 CAP"),
    ("Rosuvas", "Rosuvastatin", "Tablets", "10mg", 128, 158, "10 TAB"),
    ("Atorva", "Atorvastatin", "Tablets", "10mg", 78, 98, "10 TAB"),
    ("Clopitab", "Clopidogrel", "Tablets", "75mg", 88, 112, "10 TAB"),
    ("Cetzine", "Cetirizine", "Tablets", "10mg", 24, 32, "10 TAB"),
    ("Allegra 120", "Fexofenadine", "Tablets", "120mg", 148, 178, "10 TAB"),
    ("Montek LC", "Montelukast + Levocetirizine", "Tablets", "", 148, 184, "10 TAB"),
    ("Levocet", "Levocetirizine", "Tablets", "5mg", 38, 48, "10 TAB"),
    ("Avil", "Pheniramine", "Tablets", "25mg", 14, 22, "10 TAB"),
    ("Asthalin", "Salbutamol", "Inhaler", "100mcg", 128, 158, "200 MD"),
    ("Foracort", "Formoterol + Budesonide", "Inhaler", "", 348, 398, "120 MD"),
    ("Seroflo", "Salmeterol + Fluticasone", "Inhaler", "", 428, 488, "120 MD"),
    ("Deriphyllin", "Etophylline + Theophylline", "Tablets", "", 38, 52, "10 TAB"),
    ("Ascoril LS", "Cough Formulation", "Syrup", "", 118, 148, "100 ML"),
    ("Benadryl", "Diphenhydramine", "Syrup", "", 128, 158, "100 ML"),
    ("Grilinctus", "Cough Formulation", "Syrup", "", 108, 132, "100 ML"),
    ("Thyronorm", "Thyroxine", "Tablets", "50mcg", 128, 158, "120 TAB"),
    ("Eltroxin", "Thyroxine", "Tablets", "100mcg", 148, 178, "120 TAB"),
    ("Shelcal 500", "Calcium + Vitamin D3", "Tablets", "", 148, 178, "15 TAB"),
    ("Calcimax", "Calcium", "Tablets", "", 128, 158, "15 TAB"),
    ("Neurobion Forte", "Vitamin B Complex", "Tablets", "", 42, 56, "30 TAB"),
    ("Becosules", "Vitamin B Complex", "Capsules", "", 48, 62, "20 CAP"),
    ("Zincovit", "Multivitamin", "Tablets", "", 108, 138, "15 TAB"),
    ("Limcee", "Vitamin C", "Tablets", "500mg", 28, 38, "15 TAB"),
    ("Uprise D3", "Cholecalciferol", "Sachet", "60000IU", 28, 38, "1 SACHET"),
    ("Dexorange", "Iron Tonic", "Syrup", "", 148, 182, "200 ML"),
    ("Autrin", "Iron + Folic Acid", "Capsules", "", 68, 88, "15 CAP"),
    ("Livogen", "Iron + Folic Acid", "Tablets", "", 58, 74, "15 TAB"),
    ("Orofer XT", "Ferrous Ascorbate", "Tablets", "", 148, 178, "10 TAB"),
    ("Betadine", "Povidone Iodine", "Solution", "5%", 118, 148, "100 ML"),
    ("Soframycin", "Framycetin", "Cream", "1%", 48, 62, "30 GM"),
    ("Candid", "Clotrimazole", "Powder", "1%", 108, 132, "100 GM"),
    ("Candid B", "Clotrimazole + Beclomethasone", "Cream", "", 78, 96, "15 GM"),
    ("Quadriderm RF", "Steroid Combination", "Cream", "", 108, 132, "20 GM"),
    ("T-Bact", "Mupirocin", "Ointment", "2%", 128, 158, "5 GM"),
    ("Silverex", "Silver Sulphadiazine", "Cream", "", 98, 124, "20 GM"),
    ("ORS Sachet", "Oral Rehydration Salts", "Powder", "", 18, 26, "21 GM"),
    ("Electral", "Oral Rehydration Salts", "Powder", "", 22, 30, "21 GM"),
    ("Enterogermina", "Probiotic", "Suspension", "", 178, 218, "5X5 ML"),
    ("Sporlac", "Probiotic", "Tablets", "", 78, 98, "10 TAB"),
    ("Vizylac", "Probiotic", "Capsules", "", 88, 108, "10 CAP"),
    ("Zincolak", "Zinc", "Syrup", "", 68, 86, "60 ML"),
    ("Sinarest", "Cold Combination", "Tablets", "", 58, 74, "10 TAB"),
    ("Cheston Cold", "Cold Combination", "Tablets", "", 48, 62, "10 TAB"),
    ("Vicks Action 500", "Cold Combination", "Tablets", "", 38, 50, "10 TAB"),
    ("Otrivin", "Xylometazoline", "Nasal Drops", "0.1%", 78, 96, "10 ML"),
    ("Nasivion", "Oxymetazoline", "Nasal Drops", "", 68, 86, "10 ML"),
    ("Refresh Tears", "Carboxymethylcellulose", "Eye Drops", "", 128, 158, "10 ML"),
    ("Moxifax", "Moxifloxacin", "Eye Drops", "0.5%", 108, 132, "5 ML"),
    ("Ciplox Eye", "Ciprofloxacin", "Eye Drops", "0.3%", 28, 38, "10 ML"),
    ("Duphaston", "Dydrogesterone", "Tablets", "10mg", 528, 588, "10 TAB"),
    ("Folvite", "Folic Acid", "Tablets", "5mg", 28, 38, "45 TAB"),
    ("Evion 400", "Vitamin E", "Capsules", "400mg", 48, 62, "10 CAP"),
    ("Wysolone", "Prednisolone", "Tablets", "10mg", 38, 52, "10 TAB"),
    ("Omnacortil", "Prednisolone", "Tablets", "20mg", 48, 62, "10 TAB"),
    ("Defcort", "Deflazacort", "Tablets", "6mg", 108, 138, "10 TAB"),
    ("Alprax", "Alprazolam", "Tablets", "0.25mg", 28, 38, "15 TAB"),
    ("Etizola", "Etizolam", "Tablets", "0.5mg", 48, 62, "10 TAB"),
    ("Gabapin", "Gabapentin", "Tablets", "300mg", 128, 158, "10 TAB"),
    ("Pregabid", "Pregabalin", "Capsules", "75mg", 148, 178, "10 CAP"),
    ("Udiliv", "Ursodeoxycholic Acid", "Tablets", "300mg", 428, 488, "10 TAB"),
    ("Liv 52", "Hepatoprotective", "Tablets", "", 108, 132, "60 TAB"),
    ("Cremaffin", "Laxative", "Syrup", "", 178, 218, "225 ML"),
    ("Dulcolax", "Bisacodyl", "Tablets", "5mg", 68, 88, "10 TAB"),
    ("Looz", "Lactulose", "Syrup", "", 188, 228, "200 ML"),
    ("Nurokind Plus", "Methylcobalamin", "Capsules", "", 148, 178, "10 CAP"),
    ("Rejunuron", "Methylcobalamin", "Capsules", "", 128, 158, "10 CAP"),
]

SUPPLIERS = [
    "Krishna Pharma Distributors", "Sai Medical Agencies", "Shubham Drug House",
    "Maharashtra Medico Supplies", "Ganesh Pharma Traders",
    "Deccan Healthcare Supplies", "Western Drug Distributors",
]

LETTERS = "ABCDEFGHJKLMNPRSTUVWXYZ"
MONTH_ABBR = ["Jan", "Feb", "Mar", "Apr", "May", "Jun",
              "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]


def batch_code() -> str:
    """Batch codes in Indian pharma follow no single convention; mimic several."""
    style = rng.randrange(6)
    if style == 0:
        return f"{rng.choice(LETTERS)}{rng.choice(LETTERS)}{rng.randrange(10, 99)}{rng.randrange(1000, 9999)}"
    if style == 1:
        return f"{rng.randrange(10, 99)}{rng.choice(LETTERS)}{rng.randrange(100, 999)}{rng.choice(LETTERS)}"
    if style == 2:
        return f"{''.join(rng.choice(LETTERS) for _ in range(3))}-{rng.randrange(1000, 9999)}"
    if style == 3:
        return f"{rng.randrange(100000, 999999)}{rng.choice(LETTERS)}"
    if style == 4:
        return f"{rng.choice(LETTERS)}{rng.randrange(2300, 2612)}{rng.randrange(10, 99)}"
    return f"{''.join(rng.choice(LETTERS) for _ in range(2))}{rng.randrange(240, 262)}{rng.randrange(100, 999)}"


def expiry() -> str:
    """Five different renderings, all of which appear in real exports."""
    year = rng.choice([2026, 2027, 2027, 2028, 2028, 2029])
    month = rng.randrange(1, 13)
    short = str(year)[2:]
    return rng.choice([
        f"{month:02d}/{short}",
        f"{month:02d}-{year}",
        f"{MONTH_ABBR[month - 1]}-{short}",
        f"{month:02d}{year}",
        f"{year}-{month:02d}-28",
    ])


def main(target_lines: int = 316, out_name: str = "pharmacy_inventory_full.csv") -> None:
    feed = [r for r in load_feed_from_db()
            if r.matchable and len(r.batch_key) >= 6 and r.product_name]
    if not feed:
        raise SystemExit("Feed is empty. Run: python backend/sync.py")

    critical = [r for r in feed if r.severity == "CRITICAL"]
    high = [r for r in feed if r.severity == "HIGH"]
    info = [r for r in feed if r.severity == "INFO"]
    for bucket in (critical, high, info):
        rng.shuffle(bucket)

    rows: list[list] = []
    used: set[str] = set()

    per_product = max(2, round(target_lines / len(CATALOGUE)))
    for brand, molecule, form, strength, low, high_price, pack in CATALOGUE:
        # A real shop holds several live lots of a fast mover; a larger chain
        # branch holds more, which is what scales this file up.
        for _ in range(rng.randrange(max(1, per_product - 2), per_product + 3)):
            code = batch_code()
            while code in used:
                code = batch_code()
            used.add(code)
            name = f"{brand} {strength}".strip() if strength else brand
            name = (f"{name} ({molecule} {form})" if rng.random() < 0.35
                    else f"{name} {form}")
            rows.append([code, name, rng.choice(MFR), rng.randrange(0, 480), pack,
                         round(rng.uniform(low, high_price), 2), expiry(),
                         rng.choice(SUPPLIERS)])

    seeded: list[tuple] = []

    def plant(rec, kind: str, batch: str | None = None) -> None:
        rows.append([batch or rec.batch_no, rec.product_name, rec.manufacturer,
                     rng.randrange(12, 220), "UNIT",
                     round(rng.uniform(24, 320), 2), expiry(),
                     rng.choice(SUPPLIERS)])
        seeded.append((kind, rec.severity, batch or rec.batch_no, rec.product_name[:46]))

    for rec in critical[:3] + high[:5] + info[:2]:
        plant(rec, "exact")

    # Transcription slips a person genuinely makes when copying from a strip.
    plant(high[5], "typo-case", high[5].batch_key.lower())
    plant(high[6], "typo-space", high[6].batch_key[:3] + " " + high[6].batch_key[3:])

    # Collision traps: a real failed batch code carried by an unrelated product.
    # These must NOT raise a confirmed alert.
    for rec, (product, firm) in [
        (critical[4], ("Shelcal 500 Calcium Tablets", "Torrent Pharmaceuticals Ltd")),
        (high[8], ("Limcee Vitamin C 500mg Tablets", "Abbott India Ltd")),
    ]:
        rows.append([rec.batch_no, product, firm, rng.randrange(80, 300), "TAB",
                     round(rng.uniform(28, 160), 2), expiry(), rng.choice(SUPPLIERS)])
        seeded.append(("TRAP", "must NOT alert", rec.batch_no, product))

    # Rows the importer has to refuse, with a reason the pharmacist can read.
    rows.append(["Not Applicable", "Loose strips received without label",
                 "Unknown", 22, "TAB", 0, "", ""])
    rows.append(["", "Damaged consignment - batch illegible",
                 "Aristo Pharmaceuticals Pvt Ltd", 8, "TAB", 45.0, "06/27", ""])
    rows.append(["NIL", "Physician sample - not for sale", "Cipla Ltd",
                 5, "TAB", 0, "", ""])

    rng.shuffle(rows)

    buf = io.StringIO()
    writer = csv.writer(buf, lineterminator="\n")
    writer.writerow(["APOLLO PHARMACY - ANDHERI WEST"])
    writer.writerow(["Purchase Register / Closing Stock Statement"])
    writer.writerow(["Drug Licence No: MH-MUM-20B-447213 / 21B-447214"])
    writer.writerow(["Period: 01-04-2026 to 22-08-2026"])
    writer.writerow(["Generated by: RetailPharma Billing v7.2"])
    writer.writerow([])
    writer.writerow(["Batch No", "Item Name", "Company", "Closing Qty",
                     "Pack", "MRP", "Exp Date", "Party Name"])
    for i, row in enumerate(rows):
        writer.writerow(row)
        if i and i % 97 == 0:
            writer.writerow([])          # page-break blank line, as exports emit
    writer.writerow([])
    writer.writerow(["", "", "", "Total Line Items", len(rows), "", "", ""])

    out = ROOT / "samples" / out_name
    out.write_text(buf.getvalue(), encoding="utf-8-sig", newline="")

    print(f"wrote {out.relative_to(ROOT)}  -  {len(rows)} stock lines")
    print(f"seeded {len(seeded)} known batches:\n")
    for kind, severity, batch, product in seeded:
        print(f"  {kind:11s} {severity:16s} {batch:18s} {product}")


if __name__ == "__main__":
    import argparse
    ap = argparse.ArgumentParser(description="Generate a pharmacy purchase register")
    ap.add_argument("--lines", type=int, default=316,
                    help="approximate number of stock lines to produce")
    ap.add_argument("--out", default="pharmacy_inventory_full.csv")
    a = ap.parse_args()
    main(a.lines, a.out)
