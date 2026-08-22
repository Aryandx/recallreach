"""
Clear a pharmacy's shelf so a fresh register can be imported.

    python backend/reset_shelf.py              # inventory, alerts, import history
    python backend/reset_shelf.py --ledger     # also wipe the compliance ledger
    python backend/reset_shelf.py --pharmacy 2

Why this is a script and not a button:

The application deliberately offers no way to delete inventory, alerts or ledger
entries. The ledger's whole value is that it cannot be tidied up after the fact -
`ledger.py` exposes no update or delete function, and the Supabase policy set
has no UPDATE or DELETE policy at all, so Postgres refuses those statements even
for the service role.

Resetting is therefore an out-of-band maintenance action, run against the
database by someone with shell access, not something a signed-in pharmacist can
do from the interface. Keeping it here rather than behind an API route is the
point: it is a demo and development tool, and putting it in the UI would quietly
destroy the property the whole compliance story rests on.

The CDSCO feed is never touched - re-fetching six thousand records to clear a
shelf would be pointless, and the feed is not tenant data.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from db import db


def counts(pharmacy_id: int) -> dict:
    return {
        "inventory": db.scalar("SELECT COUNT(*) FROM inventory WHERE pharmacy_id = ?",
                               (pharmacy_id,)),
        "alerts": db.scalar("SELECT COUNT(*) FROM alert WHERE pharmacy_id = ?",
                            (pharmacy_id,)),
        "imports": db.scalar("SELECT COUNT(*) FROM import_run WHERE pharmacy_id = ?",
                             (pharmacy_id,)),
        "ledger": db.scalar("SELECT COUNT(*) FROM ledger WHERE pharmacy_id = ?",
                            (pharmacy_id,)),
    }


def reset(pharmacy_id: int, clear_ledger: bool = False) -> tuple[dict, dict]:
    before = counts(pharmacy_id)

    # Order matters: alerts reference inventory rows, so they go first.
    db.execute("DELETE FROM alert WHERE pharmacy_id = ?", (pharmacy_id,))
    db.execute("DELETE FROM inventory WHERE pharmacy_id = ?", (pharmacy_id,))
    db.execute("DELETE FROM import_run WHERE pharmacy_id = ?", (pharmacy_id,))

    if clear_ledger:
        db.execute("DELETE FROM ledger WHERE pharmacy_id = ?", (pharmacy_id,))

    return before, counts(pharmacy_id)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--pharmacy", type=int, default=1, help="pharmacy id (default 1)")
    ap.add_argument("--ledger", action="store_true",
                    help="also delete compliance ledger entries")
    args = ap.parse_args()

    db.init_schema()
    pharmacy = db.row("SELECT id, name FROM pharmacy WHERE id = ?", (args.pharmacy,))
    if not pharmacy:
        print(f"No pharmacy with id {args.pharmacy}.")
        return 1

    before, after = reset(args.pharmacy, args.ledger)

    print(f"\n  {pharmacy['name']}  (pharmacy {pharmacy['id']})\n")
    for key in ("inventory", "alerts", "imports", "ledger"):
        kept = "" if (key != "ledger" or args.ledger) else "   kept - append-only record"
        print(f"    {key:11s} {before[key]:>6,} -> {after[key]:>6,}{kept}")

    feed = db.scalar("SELECT COUNT(*) FROM nsq_batch")
    print(f"\n    CDSCO feed  {feed:>6,}    untouched\n")
    print("  Shelf is clear. Import a register from the app, or:")
    print("    python -c \"import sys;sys.path.insert(0,'backend');"
          "import csvimport as c;"
          "print(c.commit(1, c.parse(open('samples/pharmacy_inventory_large.csv','rb')"
          ".read()), 'cli'))\"\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
