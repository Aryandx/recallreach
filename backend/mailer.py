"""
Alert email delivery via AWS SES.

Three modes, chosen automatically so the application always runs:

  console  no AWS credentials present. Emails are rendered and written to
           data/outbox/ as .html files and logged. Nothing leaves the machine.
  sandbox  credentials present, SES still in its default sandbox. Only verified
           recipient addresses will actually receive mail; SES rejects the rest,
           and we surface that rejection rather than swallowing it.
  live     credentials present and production access granted.

SES bills per message, not per hour: 3,000 messages a month costs well under a
hundred rupees, and new accounts get a free allowance. The console mode exists
so that none of that is on the critical path for a demo.
"""

from __future__ import annotations

import html
import os
import re
from datetime import datetime, timezone
from pathlib import Path

OUTBOX = Path(os.getenv("RECALLREACH_DATA")
              or Path(__file__).resolve().parent.parent / "data") / "outbox"

SES_REGION = os.getenv("AWS_REGION", "ap-south-1")
SES_SENDER = os.getenv("SES_SENDER", "")
SES_CONFIG_SET = os.getenv("SES_CONFIGURATION_SET", "")

SEVERITY_COLOUR = {"CRITICAL": "#c0332a", "HIGH": "#b06a1a", "INFO": "#4a5568"}


def _credentials_present() -> bool:
    return bool(
        os.getenv("AWS_ACCESS_KEY_ID") and os.getenv("AWS_SECRET_ACCESS_KEY")
        and SES_SENDER
    )


def mode() -> str:
    return "ses" if _credentials_present() else "console"


def _esc(value) -> str:
    return html.escape(str(value or ""))


def render_alert_email(pharmacy: dict, alerts: list[dict]) -> tuple[str, str, str]:
    """Returns (subject, html_body, text_body)."""
    critical = [a for a in alerts if a.get("severity") == "CRITICAL"]
    review = [a for a in alerts if a.get("band") == "REVIEW"]

    if critical:
        subject = (f"URGENT: {len(critical)} critical batch alert"
                   f"{'s' if len(critical) != 1 else ''} in your stock")
    else:
        subject = f"{len(alerts)} batch alert{'s' if len(alerts) != 1 else ''} in your stock"

    rows = []
    for a in alerts:
        colour = SEVERITY_COLOUR.get(a.get("severity", "INFO"), "#4a5568")
        confirm = ("<br><em style='color:#b06a1a'>Confirm before acting - "
                   "match needs verification</em>" if a.get("band") == "REVIEW" else "")
        rows.append(f"""
        <tr>
          <td style="padding:10px;border-bottom:1px solid #e2e8f0">
            <strong style="color:{colour}">{_esc(a.get('severity'))}</strong><br>
            <span style="font-size:12px;color:#4a5568">Class {_esc(a.get('recall_class'))}</span>
          </td>
          <td style="padding:10px;border-bottom:1px solid #e2e8f0">
            <strong>{_esc(a.get('product_name'))}</strong><br>
            <code style="font-size:12px">{_esc(a.get('batch_no'))}</code>{confirm}
          </td>
          <td style="padding:10px;border-bottom:1px solid #e2e8f0;font-size:13px">
            {_esc(a.get('failure_text'))[:160]}
          </td>
          <td style="padding:10px;border-bottom:1px solid #e2e8f0;font-size:13px;
                     white-space:nowrap">
            {_esc(a.get('deadline_at', '')[:16].replace('T', ' '))}
          </td>
        </tr>""")

    body = f"""
    <div style="font-family:Segoe UI,Arial,sans-serif;max-width:760px;margin:0 auto;
                color:#1a202c">
      <div style="background:#1a202c;color:#fff;padding:16px 20px">
        <div style="font-size:18px;font-weight:600">RecallReach &mdash; batch safety alert</div>
        <div style="font-size:13px;opacity:.75">{_esc(pharmacy.get('name'))}
          &nbsp;|&nbsp; Licence {_esc(pharmacy.get('licence_no') or 'n/a')}</div>
      </div>
      <div style="padding:18px 20px;background:#fff">
        <p style="margin:0 0 14px">
          {len(alerts)} batch{'es' if len(alerts) != 1 else ''} currently on your
          shelf appear in CDSCO's published Not-of-Standard-Quality data.
          {f"<strong>{len(critical)} require sale to stop within 24 hours.</strong>"
             if critical else ""}
        </p>
        <table style="width:100%;border-collapse:collapse;font-size:14px">
          <tr style="background:#f7fafc;text-align:left">
            <th style="padding:8px">Severity</th><th style="padding:8px">Product / batch</th>
            <th style="padding:8px">Published finding</th><th style="padding:8px">Act by</th>
          </tr>
          {''.join(rows)}
        </table>
        {"<p style='margin-top:14px;font-size:13px;color:#b06a1a'>"
         f"{len(review)} of these are probable matches that need your confirmation "
         "before any action is recorded.</p>" if review else ""}
        <p style="margin-top:18px;font-size:12px;color:#4a5568;line-height:1.5">
          This message relays findings published by CDSCO. It is a compliance aid,
          not a clinical opinion. Recall powers rest with the regulator. Actions you
          record in the application are written to a timestamped ledger that can be
          produced for a Drugs Inspector.
        </p>
      </div>
    </div>"""

    text_lines = [f"Batch safety alert - {pharmacy.get('name')}", ""]
    for a in alerts:
        text_lines.append(
            f"[{a.get('severity')}] {a.get('product_name')} "
            f"batch {a.get('batch_no')} - {str(a.get('failure_text'))[:90]} "
            f"(act by {str(a.get('deadline_at'))[:16]})"
        )
    return subject, body, "\n".join(text_lines)


def send(to_address: str, subject: str, html_body: str, text_body: str) -> dict:
    """Deliver, or write to the outbox when credentials are absent."""
    if not to_address:
        return {"ok": False, "mode": mode(), "error": "no recipient address"}

    if not _credentials_present():
        OUTBOX.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S")
        safe = re.sub(r"[^a-zA-Z0-9]+", "_", to_address)[:40]
        path = OUTBOX / f"{stamp}_{safe}.html"
        path.write_text(
            f"<!-- To: {to_address}\n     Subject: {subject} -->\n{html_body}",
            encoding="utf-8",
        )
        return {"ok": True, "mode": "console", "path": str(path),
                "note": "AWS credentials not set - email written to outbox instead"}

    try:
        import boto3
        from botocore.exceptions import ClientError
    except ImportError:
        return {"ok": False, "mode": "ses", "error": "boto3 not installed"}

    client = boto3.client("ses", region_name=SES_REGION)
    args = {
        "Source": SES_SENDER,
        "Destination": {"ToAddresses": [to_address]},
        "Message": {
            "Subject": {"Data": subject, "Charset": "UTF-8"},
            "Body": {
                "Html": {"Data": html_body, "Charset": "UTF-8"},
                "Text": {"Data": text_body, "Charset": "UTF-8"},
            },
        },
    }
    if SES_CONFIG_SET:
        args["ConfigurationSetName"] = SES_CONFIG_SET

    try:
        resp = client.send_email(**args)
        return {"ok": True, "mode": "ses", "message_id": resp["MessageId"]}
    except ClientError as exc:
        code = exc.response.get("Error", {}).get("Code", "")
        msg = exc.response.get("Error", {}).get("Message", str(exc))
        # The single most common first-run failure: SES starts every account in
        # a sandbox where only verified addresses can receive mail. Say so
        # plainly instead of reporting a generic failure.
        if "not verified" in msg.lower() or code == "MessageRejected":
            msg += (" | SES sandbox: verify this recipient in the SES console, "
                    "or request production access.")
        return {"ok": False, "mode": "ses", "error": f"{code}: {msg}"}
