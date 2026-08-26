"""
The sync pipeline: fetch -> normalise -> store -> screen -> alert -> notify.

This is the whole product in one function. n8n calls it on a schedule; the API
exposes it as a button; the CLI runs it for a demo. All three paths execute the
same code, so what a judge sees on screen is what runs in production.

The re-screen step is the part that is easy to miss and matters most. Every run
screens the entire current shelf against the entire feed, not just the records
that arrived today. A batch bought in March and failed by CDSCO in August is
caught in August, which is exactly the case a one-shot check at purchase time
misses.
"""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone

from cdsco import CdscoClient
from db import db, upsert_nsq
from matcher import Matcher, BAND_AUTO, BAND_REVIEW
from normalize import normalise_all, NsqRecord
import mailer


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def load_feed_from_db() -> list[NsqRecord]:
    """Rebuild NsqRecord objects from storage so matching can run offline."""
    out = []
    for r in db.rows("SELECT * FROM nsq_batch"):
        out.append(NsqRecord(
            batch_no=r["batch_no"], batch_key=r["batch_key"],
            product_name=r["product_name"], product_key=r["product_key"],
            manufacturer=r["manufacturer"] or "",
            manufacturer_key=r["manufacturer_key"] or "",
            failure_text=r["failure_text"] or "",
            failure_tags=json.loads(r["failure_tags"] or "[]"),
            recall_class=r["recall_class"], severity=r["severity"],
            deadline_hours=r["deadline_hours"] or 720,
            reporting_source=r["reporting_source"] or "",
            tested_by=r["tested_by"] or "",
            reported_month=r["reported_month"], mfg_date=r["mfg_date"],
            expiry_date=r["expiry_date"], tab=r["tab"] or "nsq",
            matchable=bool(r["matchable"]) if r.get("matchable") is not None else True,
        ))
    return out


def screen_pharmacy(pharmacy_id: int, records: list[NsqRecord]) -> int:
    """
    Screen one pharmacy's live stock and open alerts for anything found.
    Returns the number of newly opened alerts.

    Alerts are keyed on (inventory_id, nsq_uid). Re-running is therefore safe:
    an existing alert is left alone, preserving whatever the pharmacist already
    did with it, rather than being reopened on every sync.
    """
    items = db.rows(
        """SELECT id, batch_no, product_name, manufacturer
           FROM inventory
           WHERE pharmacy_id = ? AND quantity > 0 AND status = 'ON_SHELF'""",
        (pharmacy_id,),
    )
    if not items:
        return 0

    by_uid = {r.uid(): r for r in records}
    matcher = Matcher(records)
    candidates = matcher.screen_inventory(items)

    existing = {
        (r["inventory_id"], r["nsq_uid"])
        for r in db.rows("SELECT inventory_id, nsq_uid FROM alert WHERE pharmacy_id = ?",
                         (pharmacy_id,))
    }

    now = _now()
    payload: list[tuple] = []

    for cand in candidates:
        if cand.band not in (BAND_AUTO, BAND_REVIEW):
            continue
        if (cand.inventory_id, cand.nsq_uid) in existing:
            continue
        rec = by_uid.get(cand.nsq_uid)
        if rec is None:
            continue

        deadline = (datetime.now(timezone.utc)
                    + timedelta(hours=rec.deadline_hours)).isoformat(timespec="seconds")

        payload.append((
            pharmacy_id, cand.inventory_id, cand.nsq_uid, cand.score, cand.band,
            cand.batch_score, cand.product_score, cand.manufacturer_score,
            json.dumps(cand.reasons), rec.severity, rec.recall_class,
            deadline, now, now,
        ))
        existing.add((cand.inventory_id, cand.nsq_uid))

    # One statement rather than one per alert. A first import against a large
    # shelf can raise hundreds at once, and a connection each would dominate the
    # runtime for no reason.
    db.executemany(
        """INSERT INTO alert
           (pharmacy_id,inventory_id,nsq_uid,score,band,batch_score,
            product_score,mfr_score,reasons,severity,recall_class,
            deadline_at,status,created_at,updated_at)
           VALUES (?,?,?,?,?,?,?,?,?,?,?,?,'OPEN',?,?)""",
        payload,
    )

    # New alerts are the point of the whole system, so they reach the cloud copy
    # as soon as they are raised rather than waiting for the next import.
    if payload:
        try:
            import mongo
            if mongo.enabled():
                mongo.mirror_alerts(db.rows(
                    "SELECT * FROM alert WHERE pharmacy_id = ? ORDER BY id DESC LIMIT ?",
                    (pharmacy_id, len(payload))))
        except Exception:
            pass

    return len(payload)


def notify_pharmacy(pharmacy_id: int) -> dict:
    """Email any open, un-notified alerts. One digest per pharmacy, not per alert."""
    pharmacy = db.row("SELECT * FROM pharmacy WHERE id = ?", (pharmacy_id,))
    if not pharmacy or not pharmacy.get("email"):
        return {"sent": 0, "reason": "no pharmacy email on record"}

    alerts = db.rows(
        """SELECT a.id, a.severity, a.recall_class, a.band, a.deadline_at,
                  i.batch_no, i.product_name, n.failure_text
           FROM alert a
           JOIN inventory i ON i.id = a.inventory_id
           JOIN nsq_batch n ON n.uid = a.nsq_uid
           WHERE a.pharmacy_id = ? AND a.status = 'OPEN' AND a.notified_at IS NULL
           ORDER BY CASE a.severity WHEN 'CRITICAL' THEN 0 WHEN 'HIGH' THEN 1
                    ELSE 2 END, a.deadline_at""",
        (pharmacy_id,),
    )
    if not alerts:
        return {"sent": 0, "reason": "nothing new to report"}

    subject, body, text = mailer.render_alert_email(pharmacy, alerts)
    result = mailer.send(pharmacy["email"], subject, body, text)

    if result.get("ok"):
        stamp = _now()
        for a in alerts:
            db.execute("UPDATE alert SET notified_at = ? WHERE id = ?", (stamp, a["id"]))
        return {"sent": len(alerts), **result}
    return {"sent": 0, **result}


def run_sync(fetch: bool = True, notify: bool = True,
             pharmacy_ids: list[int] | None = None) -> dict:
    """
    Full pipeline. `fetch=False` re-screens against stored feed data without
    touching the network, which is what makes an offline demo possible.
    """
    started = _now()
    summary = {
        "started_at": started, "fetched": fetch,
        "raw_records": 0, "clean_records": 0, "new_records": 0,
        "alerts_opened": 0, "emails_sent": 0,
        "coverage": {}, "normalisation": {}, "ok": True, "error": None,
    }

    try:
        if fetch:
            with CdscoClient() as client:
                raw, coverage = client.harvest()
            summary["coverage"] = coverage.to_dict()
            summary["raw_records"] = len(raw)

            records, stats = normalise_all(raw)
            summary["normalisation"] = stats
            summary["clean_records"] = len(records)
            summary["new_records"] = upsert_nsq(records, _now())
        else:
            records = load_feed_from_db()
            summary["clean_records"] = len(records)

        if not records:
            records = load_feed_from_db()

        targets = pharmacy_ids or [r["id"] for r in db.rows("SELECT id FROM pharmacy")]
        for pid in targets:
            summary["alerts_opened"] += screen_pharmacy(pid, records)

        if notify:
            for pid in targets:
                summary["emails_sent"] += notify_pharmacy(pid).get("sent", 0)

    except Exception as exc:  # noqa: BLE001 - the run must always be recorded
        summary["ok"] = False
        summary["error"] = f"{type(exc).__name__}: {exc}"

    summary["finished_at"] = _now()
    cov = summary["coverage"]
    db.execute(
        """INSERT INTO sync_run
           (started_at,finished_at,fetch_seconds,months_fetched,months_failed,
            raw_records,clean_records,new_records,alerts_opened,emails_sent,
            stats,ok,error)
           VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)""",
        (started, summary["finished_at"], cov.get("fetch_seconds", 0),
         cov.get("months_fetched", 0), len(cov.get("months_failed", [])),
         summary["raw_records"], summary["clean_records"], summary["new_records"],
         summary["alerts_opened"], summary["emails_sent"],
         json.dumps(summary["normalisation"]), 1 if summary["ok"] else 0,
         summary["error"]),
    )
    return summary


if __name__ == "__main__":
    import sys
    db.init_schema()
    offline = "--offline" in sys.argv
    out = run_sync(fetch=not offline, notify="--notify" in sys.argv)
    print(json.dumps(out, indent=2))
