"""
Live statistics.

Everything here is computed from the database at request time. There are no
stored counters, because a stored counter is a second source of truth that
drifts from the first one and then quietly lies. The queries are cheap - the
largest table is a few thousand rows with an index on the columns being grouped.

The panel answers three separate questions, and keeping them separate matters:

  what is on this shelf        tenant-scoped, the pharmacist's own position
  what is in the national feed  public data, identical for every tenant
  is the system actually working  coverage, latency, repair counts
"""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone

from db import db


def _now():
    return datetime.now(timezone.utc)


def pharmacy_stats(pharmacy_id: int) -> dict:
    counts = db.row(
        """SELECT
             (SELECT COUNT(*) FROM inventory
                WHERE pharmacy_id=? AND status='ON_SHELF')                     AS lines,
             (SELECT COALESCE(SUM(quantity),0) FROM inventory
                WHERE pharmacy_id=? AND status='ON_SHELF')                     AS units,
             (SELECT COALESCE(SUM(quantity*unit_price),0) FROM inventory
                WHERE pharmacy_id=? AND status='ON_SHELF')                     AS stock_value,
             (SELECT COUNT(*) FROM alert WHERE pharmacy_id=?)                  AS alerts_total,
             (SELECT COUNT(*) FROM alert WHERE pharmacy_id=? AND status='OPEN') AS alerts_open,
             (SELECT COUNT(*) FROM ledger WHERE pharmacy_id=?)                 AS ledger_entries,
             (SELECT COUNT(*) FROM import_run WHERE pharmacy_id=?)             AS imports
        """, (pharmacy_id,) * 7)

    by_severity = {r["severity"]: r["n"] for r in db.rows(
        """SELECT severity, COUNT(*) n FROM alert
           WHERE pharmacy_id=? AND status='OPEN' GROUP BY severity""", (pharmacy_id,))}
    by_band = {r["band"]: r["n"] for r in db.rows(
        """SELECT band, COUNT(*) n FROM alert
           WHERE pharmacy_id=? AND status='OPEN' GROUP BY band""", (pharmacy_id,))}
    by_status = {r["status"]: r["n"] for r in db.rows(
        "SELECT status, COUNT(*) n FROM alert WHERE pharmacy_id=? GROUP BY status",
        (pharmacy_id,))}
    by_action = {r["action"]: r["n"] for r in db.rows(
        "SELECT action, COUNT(*) n FROM ledger WHERE pharmacy_id=? GROUP BY action",
        (pharmacy_id,))}

    at_risk = db.row(
        """SELECT COALESCE(SUM(i.quantity*i.unit_price),0) AS v
           FROM alert a JOIN inventory i ON i.id=a.inventory_id
           WHERE a.pharmacy_id=? AND a.status='OPEN'""", (pharmacy_id,))["v"]

    # Deadline pressure. Overdue is counted separately from "due soon" because
    # they demand different responses - one is a warning, the other is a breach.
    now_iso = _now().isoformat(timespec="seconds")
    soon_iso = (_now() + timedelta(hours=24)).isoformat(timespec="seconds")
    deadlines = db.row(
        """SELECT
             SUM(CASE WHEN deadline_at < ? THEN 1 ELSE 0 END) AS overdue,
             SUM(CASE WHEN deadline_at >= ? AND deadline_at < ? THEN 1 ELSE 0 END) AS due_24h
           FROM alert WHERE pharmacy_id=? AND status='OPEN'""",
        (now_iso, now_iso, soon_iso, pharmacy_id))

    # Response time: how long between an alert opening and someone acting on it.
    # This is the operational number a pilot is actually judged on.
    acted = db.rows(
        """SELECT a.created_at, l.created_at AS acted_at
           FROM ledger l JOIN alert a ON a.id = l.alert_id
           WHERE l.pharmacy_id=? AND l.alert_id IS NOT NULL""", (pharmacy_id,))
    gaps = []
    for r in acted:
        try:
            delta = (datetime.fromisoformat(r["acted_at"])
                     - datetime.fromisoformat(r["created_at"])).total_seconds()
            if delta >= 0:
                gaps.append(delta)
        except (ValueError, TypeError):
            continue

    return {
        **counts,
        "stock_value": round(float(counts["stock_value"] or 0), 2),
        "value_at_risk": round(float(at_risk or 0), 2),
        "by_severity": by_severity,
        "by_band": by_band,
        "by_status": by_status,
        "by_action": by_action,
        "overdue": deadlines["overdue"] or 0,
        "due_24h": deadlines["due_24h"] or 0,
        "actions_recorded": len(gaps),
        "median_response_minutes": round(sorted(gaps)[len(gaps) // 2] / 60, 1) if gaps else None,
        "top_manufacturers": db.rows(
            """SELECT n.manufacturer AS name, COUNT(*) n
               FROM alert a JOIN nsq_batch n ON n.uid=a.nsq_uid
               WHERE a.pharmacy_id=? AND n.manufacturer <> ''
               GROUP BY n.manufacturer ORDER BY n DESC LIMIT 5""", (pharmacy_id,)),
        "recent_imports": db.rows(
            """SELECT id, filename, actor, rows_imported, rows_updated, rows_skipped,
                      alerts_opened, created_at
               FROM import_run WHERE pharmacy_id=? ORDER BY id DESC LIMIT 5""",
            (pharmacy_id,)),
    }


def feed_stats() -> dict:
    by_year = db.rows(
        """SELECT SUBSTR(reported_month,1,4) AS year, COUNT(*) AS n
           FROM nsq_batch WHERE reported_month IS NOT NULL
           GROUP BY 1 ORDER BY 1""")
    by_month = db.rows(
        """SELECT reported_month AS month, COUNT(*) AS n
           FROM nsq_batch WHERE reported_month IS NOT NULL
           GROUP BY 1 ORDER BY 1 DESC LIMIT 18""")
    by_class = {r["recall_class"]: r["n"] for r in db.rows(
        "SELECT recall_class, COUNT(*) n FROM nsq_batch GROUP BY 1")}
    by_source = db.rows(
        """SELECT reporting_source AS source, COUNT(*) n FROM nsq_batch
           GROUP BY 1 ORDER BY n DESC LIMIT 6""")
    top_firms = db.rows(
        """SELECT manufacturer AS name, COUNT(*) n FROM nsq_batch
           WHERE manufacturer <> '' GROUP BY 1 ORDER BY n DESC LIMIT 8""")
    top_failures = db.rows(
        """SELECT failure_tags, COUNT(*) n FROM nsq_batch GROUP BY 1""")

    tag_counts: dict[str, int] = {}
    for r in top_failures:
        for tag in json.loads(r["failure_tags"] or "[]"):
            tag_counts[tag] = tag_counts.get(tag, 0) + r["n"]

    return {
        "total": db.scalar("SELECT COUNT(*) FROM nsq_batch"),
        "matchable": db.scalar("SELECT COUNT(*) FROM nsq_batch WHERE matchable=1"),
        "unmatchable": db.scalar("SELECT COUNT(*) FROM nsq_batch WHERE matchable=0"),
        "spurious": db.scalar("SELECT COUNT(*) FROM nsq_batch WHERE tab='spurious'"),
        "distinct_products": db.scalar("SELECT COUNT(DISTINCT product_key) FROM nsq_batch"),
        "distinct_firms": db.scalar(
            "SELECT COUNT(DISTINCT manufacturer_key) FROM nsq_batch WHERE manufacturer <> ''"),
        "by_year": by_year,
        "by_month": list(reversed(by_month)),
        "by_class": by_class,
        "by_source": by_source,
        "top_firms": top_firms,
        "top_failures": sorted(tag_counts.items(), key=lambda kv: -kv[1])[:10],
    }


def system_stats() -> dict:
    runs = db.rows(
        """SELECT id, started_at, finished_at, fetch_seconds, months_fetched,
                  months_failed, raw_records, clean_records, new_records,
                  alerts_opened, emails_sent, ok, stats
           FROM sync_run ORDER BY id DESC LIMIT 12""")

    ok_runs = [r for r in runs if r["ok"]]
    fetches = [r["fetch_seconds"] for r in ok_runs if r["fetch_seconds"]]
    last = ok_runs[0] if ok_runs else None
    repairs = json.loads(last["stats"]) if last and last.get("stats") else {}

    total = db.scalar("SELECT COUNT(*) FROM sync_run")
    succeeded = db.scalar("SELECT COUNT(*) FROM sync_run WHERE ok=1")

    coverage = None
    if last and last["months_fetched"]:
        denom = last["months_fetched"] + (last["months_failed"] or 0)
        coverage = round(last["months_fetched"] / denom * 100, 1) if denom else None

    return {
        "runs_total": total,
        "runs_ok": succeeded,
        "reliability_percent": round(succeeded / total * 100, 1) if total else None,
        "avg_fetch_seconds": round(sum(fetches) / len(fetches), 2) if fetches else None,
        "fastest_fetch_seconds": round(min(fetches), 2) if fetches else None,
        "last_run": last,
        "coverage_percent": coverage,
        "repairs": repairs,
        "recent_runs": runs,
        "users": db.scalar("SELECT COUNT(*) FROM app_user"),
        "sessions_active": db.scalar(
            "SELECT COUNT(*) FROM session WHERE expires_at > ?",
            (_now().isoformat(timespec="seconds"),)),
        "pharmacies": db.scalar("SELECT COUNT(*) FROM pharmacy"),
    }


def everything(pharmacy_id: int) -> dict:
    from realtime import scheduler
    return {
        "pharmacy": pharmacy_stats(pharmacy_id),
        "feed": feed_stats(),
        "system": system_stats(),
        "scheduler": scheduler.status(),
        "generated_at": _now().isoformat(timespec="seconds"),
    }
