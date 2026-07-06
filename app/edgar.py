"""SEC EDGAR data client for LedgerLens.

Pulls XBRL company facts from the free SEC APIs and reshapes them into
annual fiscal-year series with citation metadata (form, accession, filed date)
attached to every data point.

SEC fair-access rules: identify with a User-Agent and stay under 10 req/s.
Responses are cached on disk so repeat screens cost zero requests.
"""

from __future__ import annotations

import json
import os
import time
from dataclasses import dataclass, field
from datetime import date, datetime
from pathlib import Path
from typing import Optional

import httpx

# SEC fair-access policy requires a contact address in the User-Agent.
_CONTACT = os.environ.get("LEDGERLENS_CONTACT", "charveepatel00@gmail.com")
USER_AGENT = f"LedgerLens/0.1 ({_CONTACT})"
TICKERS_URL = "https://www.sec.gov/files/company_tickers.json"
FACTS_URL = "https://data.sec.gov/api/xbrl/companyfacts/CIK{cik:010d}.json"

CACHE_DIR = Path(__file__).resolve().parent.parent / ".cache"
TICKER_TTL = 7 * 86400   # ticker map changes rarely
FACTS_TTL = 86400        # company facts refresh daily

ANNUAL_FORMS = {"10-K", "10-K/A"}

# Concept name -> ordered fallback list of us-gaap tags. Filers pick different
# tags for the same economic line item; first tag with usable annual data wins.
CONCEPT_TAGS: dict[str, list[str]] = {
    "revenue": [
        "RevenueFromContractWithCustomerExcludingAssessedTax",
        "Revenues",
        "RevenueFromContractWithCustomerIncludingAssessedTax",
        "SalesRevenueNet",
        "SalesRevenueGoodsNet",
    ],
    "net_income": ["NetIncomeLoss", "ProfitLoss"],
    "cfo": [
        "NetCashProvidedByUsedInOperatingActivities",
        "NetCashProvidedByUsedInOperatingActivitiesContinuingOperations",
    ],
    "assets": ["Assets"],
    "current_assets": ["AssetsCurrent"],
    "receivables": [
        "AccountsReceivableNetCurrent",
        "ReceivablesNetCurrent",
        "AccountsNotesAndLoansReceivableNetCurrent",
    ],
    "inventory": ["InventoryNet"],
    "gross_profit": ["GrossProfit"],
    "cogs": ["CostOfRevenue", "CostOfGoodsAndServicesSold", "CostOfGoodsSold"],
    "ppe_net": ["PropertyPlantAndEquipmentNet"],
    "dep_amort": [
        "DepreciationDepletionAndAmortization",
        "DepreciationAmortizationAndAccretionNet",
        "Depreciation",
    ],
    "sga": ["SellingGeneralAndAdministrativeExpense"],
    "current_liabilities": ["LiabilitiesCurrent"],
    "long_term_debt": ["LongTermDebtNoncurrent", "LongTermDebt"],
}

# Flow concepts cover a ~1 year duration; everything else is a point-in-time
# balance measured at fiscal year end.
FLOW_CONCEPTS = {"revenue", "net_income", "cfo", "cogs", "gross_profit", "dep_amort", "sga"}


@dataclass
class DataPoint:
    value: float
    tag: str
    accn: str
    form: str
    filed: str
    fy_label: str  # e.g. "FY2024"

    def citation(self, cik: int) -> dict:
        accn_nodash = self.accn.replace("-", "")
        return {
            "tag": self.tag,
            "form": self.form,
            "accession": self.accn,
            "filed": self.filed,
            "url": f"https://www.sec.gov/Archives/edgar/data/{cik}/{accn_nodash}/{self.accn}-index.htm",
        }


@dataclass
class AnnualSeries:
    """Company facts reshaped to fiscal years, newest last."""
    cik: int
    ticker: str
    name: str
    fiscal_year_ends: list[str] = field(default_factory=list)  # ISO dates
    data: dict[str, dict[str, DataPoint]] = field(default_factory=dict)  # concept -> end_date -> point

    def get(self, concept: str, end: str) -> Optional[float]:
        p = self.data.get(concept, {}).get(end)
        return p.value if p else None

    def point(self, concept: str, end: str) -> Optional[DataPoint]:
        return self.data.get(concept, {}).get(end)


class EdgarError(Exception):
    pass


def _cached_get(url: str, cache_name: str, ttl: int) -> dict:
    CACHE_DIR.mkdir(exist_ok=True)
    cache_file = CACHE_DIR / cache_name
    if cache_file.exists() and time.time() - cache_file.stat().st_mtime < ttl:
        return json.loads(cache_file.read_text())
    resp = httpx.get(url, headers={"User-Agent": USER_AGENT}, timeout=30, follow_redirects=True)
    if resp.status_code == 404:
        raise EdgarError(f"SEC has no data at {url}")
    resp.raise_for_status()
    cache_file.write_text(resp.text)
    return resp.json()


def resolve_ticker(ticker: str) -> tuple[int, str]:
    """Return (cik, company name) for a ticker symbol."""
    ticker = ticker.strip().upper()
    table = _cached_get(TICKERS_URL, "company_tickers.json", TICKER_TTL)
    for row in table.values():
        if row["ticker"] == ticker:
            return int(row["cik_str"]), row["title"]
    raise EdgarError(f"Ticker '{ticker}' not found in SEC company list (US-listed filers only).")


def _duration_days(start: str, end: str) -> int:
    return (date.fromisoformat(end) - date.fromisoformat(start)).days


def _annual_entries(entries: list[dict], is_flow: bool) -> dict[str, dict]:
    """Pick one entry per fiscal-year end date from 10-K filings, latest-filed wins."""
    best: dict[str, dict] = {}
    for e in entries:
        if e.get("form") not in ANNUAL_FORMS or "val" not in e or not e.get("end"):
            continue
        if is_flow:
            if not e.get("start") or not (300 <= _duration_days(e["start"], e["end"]) <= 420):
                continue
        elif e.get("start"):
            continue  # instant concepts must not have a duration
        end = e["end"]
        if end not in best or e.get("filed", "") > best[end].get("filed", ""):
            best[end] = e
    return best


def fetch_annual_series(ticker: str, years: int = 6) -> AnnualSeries:
    cik, name = resolve_ticker(ticker)
    facts = _cached_get(FACTS_URL.format(cik=cik), f"facts_{cik}.json", FACTS_TTL)
    gaap = facts.get("facts", {}).get("us-gaap")
    if not gaap:
        raise EdgarError(
            f"{ticker} has no US-GAAP facts (likely a foreign filer using IFRS) — not supported in v1."
        )

    series = AnnualSeries(cik=cik, ticker=ticker.upper(), name=name)

    for concept, tags in CONCEPT_TAGS.items():
        is_flow = concept in FLOW_CONCEPTS
        # Merge across fallback tags, priority-first: filers switch tags between
        # years (e.g. ASC 606 adoption), so no single tag may cover the window.
        merged: dict[str, DataPoint] = {}
        for tag in tags:
            units = gaap.get(tag, {}).get("units", {})
            entries = units.get("USD") or []
            for end, e in _annual_entries(entries, is_flow).items():
                if end not in merged:
                    merged[end] = DataPoint(
                        value=float(e["val"]),
                        tag=tag,
                        accn=e.get("accn", ""),
                        form=e.get("form", ""),
                        filed=e.get("filed", ""),
                        fy_label=f"FY{e.get('fy', date.fromisoformat(end).year)}",
                    )
        if len(merged) >= 2:  # need at least 2 years for trends
            series.data[concept] = merged

    # Anchor the fiscal-year timeline on net income (every filer reports it),
    # falling back to revenue.
    anchor = series.data.get("net_income") or series.data.get("revenue")
    if not anchor:
        raise EdgarError(f"Could not extract an annual income series for {ticker}.")
    ends = sorted(anchor.keys())[-years:]
    series.fiscal_year_ends = ends
    return series


def fy_labels(series: AnnualSeries) -> dict[str, str]:
    """Map each fiscal-year end date to a display label like 'FY2024'."""
    labels = {}
    for end in series.fiscal_year_ends:
        p = series.point("net_income", end) or series.point("revenue", end)
        # Prefer the calendar year of the period end; XBRL 'fy' is the filing's
        # fiscal year and can mislabel comparative periods.
        labels[end] = f"FY{date.fromisoformat(end).year}"
    return labels
