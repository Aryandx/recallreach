"""
Compliance ledger.

Round 1 review: "demonstrate the compliance ledger export against an inspector
workflow".

The ledger is append-only. There is no update path and no delete path anywhere
in this module or the API, because the ledger's entire value is that it cannot
be tidied up after the fact. If a pharmacist dismissed a critical alert, that
dismissal stays in the record. An audit trail that can be edited is not evidence.

Correcting an entry is done by appending a correcting entry, the way a paper
register is corrected - the original stays visible.
"""

from __future__ import annotations

import html
from datetime import datetime, timezone

from db import db

# Actions a pharmacist can record. Mapped to the duties in CDSCO's recall and
# distribution guidance rather than invented for the UI.
ACTIONS = {
    "QUARANTINE": "Stock physically segregated and withdrawn from sale",
    "RETURN": "Stock returned to supplier / distributor",
    "ESCALATE": "Reported to Drugs Inspector",
    "DISMISS": "Reviewed and judged not a match",
    "CONFIRM": "Uncertain match confirmed by pharmacist as genuine",
    "NOTE": "Observation recorded",
}

# Which actions close the alert they refer to.
CLOSING = {"QUARANTINE": "QUARANTINED", "RETURN": "RETURNED",
           "ESCALATE": "ESCALATED", "DISMISS": "DISMISSED"}


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def record_action(pharmacy_id: int, alert_id: int | None, action: str,
                  actor: str, notes: str = "") -> dict:
    """Append one entry. Returns the stored row."""
    action = (action or "").upper()
    if action not in ACTIONS:
        raise ValueError(f"unknown action {action!r}; expected one of {sorted(ACTIONS)}")
    if not actor or not actor.strip():
        # An unattributed entry is useless to an inspector.
        raise ValueError("actor is required - the ledger must say who acted")

    batch_no = product_name = None
    score = band = None

    if alert_id is not None:
        alert = db.row(
            """SELECT a.id, a.score, a.band, i.batch_no, i.product_name
               FROM alert a JOIN inventory i ON i.id = a.inventory_id
               WHERE a.id = ? AND a.pharmacy_id = ?""",
            (alert_id, pharmacy_id),
        )
        if not alert:
            raise ValueError(f"alert {alert_id} not found for this pharmacy")
        batch_no = alert["batch_no"]
        product_name = alert["product_name"]
        score = alert["score"]
        band = alert["band"]

    entry_id = db.insert_returning_id(
        """INSERT INTO ledger
           (pharmacy_id,alert_id,batch_no,product_name,action,actor,notes,
            match_score,band,created_at)
           VALUES (?,?,?,?,?,?,?,?,?,?)""",
        (pharmacy_id, alert_id, batch_no, product_name, action,
         actor.strip(), notes.strip(), score, band, _now()),
    )

    if alert_id is not None and action in CLOSING:
        db.execute("UPDATE alert SET status = ?, updated_at = ? WHERE id = ?",
                   (CLOSING[action], _now(), alert_id))
        # Quarantine and return take the stock off the shelf, so it stops being
        # screened on subsequent runs.
        if action in ("QUARANTINE", "RETURN"):
            db.execute(
                """UPDATE inventory SET status = ?
                   WHERE id = (SELECT inventory_id FROM alert WHERE id = ?)""",
                (CLOSING[action], alert_id),
            )

    entry = db.row("SELECT * FROM ledger WHERE id = ?", (entry_id,))

    # The ledger is the record an inspector reads, so it is the one thing most
    # worth having a durable copy of off this machine. Mirrored together with
    # the alert whose status this decision just changed.
    try:
        import mongo
        if mongo.enabled():
            mongo.mirror_ledger([entry] if entry else [])
            if alert_id is not None:
                mongo.mirror_alerts(
                    db.rows("SELECT * FROM alert WHERE id = ?", (alert_id,)))
                mongo.mirror_inventory_rows(db.rows(
                    "SELECT * FROM inventory WHERE id = "
                    "(SELECT inventory_id FROM alert WHERE id = ?)", (alert_id,)))
    except Exception:
        pass

    return entry


def entries(pharmacy_id: int, limit: int = 300, offset: int = 0) -> list[dict]:
    return db.rows(
        "SELECT * FROM ledger WHERE pharmacy_id = ? "
        "ORDER BY id DESC LIMIT ? OFFSET ?",
        (pharmacy_id, limit, offset),
    )


def _esc(v) -> str:
    return html.escape(str(v if v is not None else ""))


def export_html(pharmacy_id: int) -> str:
    """
    Inspector-facing export. Renders as a printable A4 document; the browser's
    "Save as PDF" turns it into a file that can be filed or emailed. Deliberately
    plain - it is a statutory register, not a dashboard.
    """
    pharmacy = db.row("SELECT * FROM pharmacy WHERE id = ?", (pharmacy_id,)) or {}
    rows = db.rows(
        "SELECT * FROM ledger WHERE pharmacy_id = ? ORDER BY id ASC", (pharmacy_id,)
    )
    generated = datetime.now(timezone.utc).strftime("%d %b %Y, %H:%M UTC")

    body = []
    for i, r in enumerate(rows, 1):
        conf = ""
        if r.get("match_score") is not None:
            conf = f"{float(r['match_score']):.0%} ({_esc(r.get('band'))})"
        body.append(f"""
          <tr>
            <td>{i}</td>
            <td class="mono">{_esc(r['created_at']).replace('T', ' ')}</td>
            <td class="mono">{_esc(r['batch_no'])}</td>
            <td>{_esc(r['product_name'])}</td>
            <td><strong>{_esc(r['action'])}</strong><br>
                <span class="muted">{_esc(ACTIONS.get(r['action'], ''))}</span></td>
            <td>{_esc(r['actor'])}</td>
            <td class="mono">{conf}</td>
            <td>{_esc(r['notes'])}</td>
          </tr>""")

    if not body:
        body.append('<tr><td colspan="8" class="muted" style="text-align:center;'
                    'padding:24px">No entries recorded.</td></tr>')

    return f"""<!doctype html>
<html><head><meta charset="utf-8">
<title>Compliance ledger - {_esc(pharmacy.get('name'))}</title>
<style>
  @page {{ size: A4 landscape; margin: 14mm; }}
  body {{ font-family: Georgia, 'Times New Roman', serif; color:#111; font-size:11pt; }}
  h1 {{ font-size:16pt; margin:0 0 2mm; }}
  .meta {{ font-size:10pt; color:#333; margin-bottom:6mm; line-height:1.5; }}
  table {{ width:100%; border-collapse:collapse; font-size:9.5pt; }}
  th {{ background:#eee; text-align:left; padding:5px 6px; border:1px solid #999; }}
  td {{ padding:5px 6px; border:1px solid #bbb; vertical-align:top; }}
  .mono {{ font-family:Consolas,monospace; font-size:9pt; white-space:nowrap; }}
  .muted {{ color:#555; font-size:8.5pt; }}
  .foot {{ margin-top:8mm; font-size:9pt; color:#333; line-height:1.6;
           border-top:1px solid #999; padding-top:3mm; }}
  .sign {{ margin-top:14mm; font-size:10pt; }}
  .sign div {{ display:inline-block; width:45%; border-top:1px solid #333;
               padding-top:2mm; margin-right:4%; }}
</style></head>
<body>
  <h1>Not-of-Standard-Quality batch register</h1>
  <div class="meta">
    <strong>{_esc(pharmacy.get('name'))}</strong>
    &nbsp;|&nbsp; Licence: {_esc(pharmacy.get('licence_no') or 'not recorded')}
    &nbsp;|&nbsp; {_esc(pharmacy.get('city'))}<br>
    Entries: {len(rows)} &nbsp;|&nbsp; Generated: {generated}<br>
    Source of findings: CDSCO published NSQ and spurious drug data
    (cdscoonline.gov.in), retrieved automatically.
  </div>
  <table>
    <tr>
      <th>#</th><th>Recorded at (UTC)</th><th>Batch</th><th>Product</th>
      <th>Action</th><th>Recorded by</th><th>Match confidence</th><th>Notes</th>
    </tr>
    {''.join(body)}
  </table>
  <div class="foot">
    This register is generated from an append-only log. Entries cannot be edited
    or deleted through the application; a correction is made by adding a further
    entry. Match confidence states how strongly the shelf item corresponded to the
    published record at the time of the alert: entries marked REVIEW were shown to
    the pharmacist as requiring confirmation before action.
    <br><br>
    Findings are relayed from CDSCO's published data. The application does not make
    a clinical or regulatory determination; recall powers rest with the authorities.
  </div>
  <div class="sign">
    <div>Signature of pharmacist / authorised person</div>
    <div>Signature and seal of Inspecting Officer</div>
  </div>
</body></html>"""
