"""
CDSCO public data client.

CDSCO publishes its Not-of-Standard-Quality (NSQ) and spurious drug alerts through
an undocumented but entirely public JSON API behind the "viewPublicNSQDrug" page.
No key, no login, plain GET. This module is the only place that talks to it.

Verified live 2026-08-22. Real response schema (NSQ tab):

    str_product_name             "Iron And Folic Acid Tablets I.P."
    str_batch_no                 "IFAT1245"
    dt_manufacturing_date        "Mar-2025"
    dt_expiry_date               "Feb-2027"
    str_manufactured_by          "Unicure India Ltd,C-21..."   (name + full address)
    str_nsq_result               "The sample does not conform to IP with respect to Description."
    str_reporting_source         "CDSCO Labs"
    str_reported_by_lab_or_state "CDL, Kolkata"
    dt_reporting_month_year      "JAN-2026"

The spurious tab carries the same fields plus str_nsq_remarks, str_firm_reply,
str_spurious_manufactured_by, and names the product `product_name_from_dtl`
instead of `str_product_name`.
"""

from __future__ import annotations

import json
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Iterable

import httpx

BASE = "https://cdscoonline.gov.in/CDSCO"

# The portal is a JSP app; it wants to look like a browser XHR or it will hand
# back the HTML shell instead of JSON.
HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) RecallReach/2.0",
    "Accept": "application/json, text/plain, */*",
    "X-Requested-With": "XMLHttpRequest",
}

MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun",
          "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]


@dataclass
class FeedCoverage:
    """What we actually managed to pull, so the UI can state coverage honestly."""
    years: list[str] = field(default_factory=list)
    months_fetched: int = 0
    months_failed: list[str] = field(default_factory=list)
    nsq_records: int = 0
    spurious_records: int = 0
    fetch_seconds: float = 0.0
    fetched_at: str = ""

    def to_dict(self) -> dict:
        return {
            "years": self.years,
            "months_fetched": self.months_fetched,
            "months_failed": self.months_failed,
            "nsq_records": self.nsq_records,
            "spurious_records": self.spurious_records,
            "fetch_seconds": round(self.fetch_seconds, 1),
            "fetched_at": self.fetched_at,
        }


class CdscoClient:
    def __init__(self, timeout: float = 60.0, retries: int = 3):
        # verify=False: the portal's TLS chain is not consistently trusted by the
        # Windows store. We are reading public government data, not sending secrets.
        self._client = httpx.Client(
            timeout=timeout, headers=HEADERS, verify=False, follow_redirects=True
        )
        self.retries = retries

    def close(self) -> None:
        self._client.close()

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()

    def _get_json(self, url: str):
        last = None
        for attempt in range(self.retries):
            try:
                r = self._client.get(url)
                r.raise_for_status()
                return r.json()
            except Exception as exc:  # noqa: BLE001 - we retry everything
                last = exc
                # Exponential backoff; the portal rate-limits sporadically.
                time.sleep(2 ** attempt)
        raise RuntimeError(f"CDSCO GET failed after {self.retries} tries: {url}") from last

    def years(self, tab: str = "nsq") -> list[str]:
        return self._get_json(f"{BASE}/reportingYears?tab={tab}")

    def months(self, year: str, tab: str = "nsq") -> list[str]:
        """Returns bare month names like ['Jan','Feb',...] - not 'Jan-2026'."""
        return self._get_json(f"{BASE}/publicReportingMonths?year={year}&tab={tab}")

    def table(self, month: str, year: str, tab: str = "nsq") -> list[dict]:
        """One month of records. `month` is a bare name; we build 'Mon-YYYY' here."""
        endpoint = "filteredNsqDrugTable" if tab == "nsq" else "filteredSpuriousDrugTable"
        url = f"{BASE}/{endpoint}?month={month}-{year}&source=&tab={tab}"
        payload = self._get_json(url)
        return payload.get("aaData", []) or []

    def harvest(self, tabs: Iterable[str] = ("nsq", "spurious"),
                progress=None) -> tuple[list[dict], FeedCoverage]:
        """Pull every month of every year. Returns (records, coverage)."""
        started = time.time()
        cov = FeedCoverage()
        out: list[dict] = []

        for tab in tabs:
            try:
                years = self.years(tab)
            except Exception:
                continue
            if tab == "nsq":
                cov.years = list(years)

            for year in years:
                try:
                    months = self.months(year, tab)
                except Exception:
                    cov.months_failed.append(f"{tab}:{year}:*")
                    continue

                for month in months:
                    label = f"{tab}:{month}-{year}"
                    try:
                        rows = self.table(month, year, tab)
                    except Exception:
                        cov.months_failed.append(label)
                        continue

                    for row in rows:
                        row["_tab"] = tab
                        row["_month"] = f"{month}-{year}"
                        row["_year"] = year
                    out.extend(rows)
                    cov.months_fetched += 1
                    if tab == "nsq":
                        cov.nsq_records += len(rows)
                    else:
                        cov.spurious_records += len(rows)
                    if progress:
                        progress(label, len(rows))

        cov.fetch_seconds = time.time() - started
        cov.fetched_at = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
        return out, cov


def harvest_to_file(path: Path, tabs=("nsq", "spurious"), verbose=True) -> FeedCoverage:
    def show(label, n):
        if verbose:
            print(f"  {label:24s} {n:5d}", flush=True)

    with CdscoClient() as client:
        records, coverage = client.harvest(tabs, progress=show)

    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps({"coverage": coverage.to_dict(), "records": records},
                   ensure_ascii=False),
        encoding="utf-8",
    )
    return coverage


if __name__ == "__main__":
    import sys

    target = Path(sys.argv[1]) if len(sys.argv) > 1 else Path("data/cdsco_raw.json")
    cov = harvest_to_file(target)
    print("\n=== COVERAGE ===")
    print(json.dumps(cov.to_dict(), indent=2))
