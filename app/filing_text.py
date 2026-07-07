"""Fetches and section-splits the prose of a company's latest 10-K.

Unlike edgar.py (which pulls structured XBRL numbers), this module pulls the
actual filing document text -- Business, Risk Factors, and MD&A -- so the RAG
layer can answer qualitative questions ("what does management say about
margin pressure?") grounded in real filing language, not just computed ratios.

SEC fair-access rules apply here too: same User-Agent, same disk cache.
"""

from __future__ import annotations

import json
import re
import time
import warnings
from dataclasses import dataclass
from pathlib import Path

import httpx
from bs4 import BeautifulSoup, XMLParsedAsHTMLWarning

from .edgar import USER_AGENT, CACHE_DIR, EdgarError, resolve_ticker

warnings.filterwarnings("ignore", category=XMLParsedAsHTMLWarning)

SUBMISSIONS_URL = "https://data.sec.gov/submissions/CIK{cik:010d}.json"
SUBMISSIONS_TTL = 86400

# Prose sections worth indexing for qualitative Q&A. Item 8 (financial
# statements) is deliberately excluded -- it's tables the metrics engine
# already computes from XBRL, and including it would just add retrieval noise.
SECTIONS_OF_INTEREST = {"1", "1A", "7", "7A"}

# Real section headers are separated from the next one by thousands of
# characters of body text; table-of-contents entries for the same headers
# sit only a few dozen characters apart. This gap threshold tells them apart
# without needing to locate the ToC explicitly.
_ITEM_PATTERN = re.compile(r"Item\s+(\d{1,2}[A-C]?)\.\s{0,4}([A-Z][^\n]{3,90})")
_MIN_SECTION_GAP = 1500


@dataclass
class FilingSection:
    item: str
    title: str
    text: str


@dataclass
class Filing10K:
    cik: int
    ticker: str
    accession: str
    filed: str
    form: str
    doc_url: str
    sections: list[FilingSection]


def _cached_get_text(url: str, cache_name: str) -> str:
    CACHE_DIR.mkdir(exist_ok=True)
    cache_file = CACHE_DIR / cache_name
    if cache_file.exists():
        return cache_file.read_text()
    resp = httpx.get(url, headers={"User-Agent": USER_AGENT}, timeout=60, follow_redirects=True)
    resp.raise_for_status()
    cache_file.write_text(resp.text)
    return resp.text


def _latest_10k_ref(cik: int) -> tuple[str, str, str, str]:
    """Return (accession, filed_date, form, primary_document) for the most recent 10-K."""
    raw = _cached_get_text(SUBMISSIONS_URL.format(cik=cik), f"submissions_{cik}.json")
    data = json.loads(raw)
    recent = data["filings"]["recent"]
    for i, form in enumerate(recent["form"]):
        if form in ("10-K", "10-K/A"):
            return (recent["accessionNumber"][i], recent["filingDate"][i], form,
                    recent["primaryDocument"][i])
    raise EdgarError("No 10-K found in this company's recent EDGAR submissions.")


def _html_to_text(html: str) -> str:
    soup = BeautifulSoup(html, "lxml")
    for tag in soup(["script", "style"]):
        tag.decompose()
    lines = (line.strip() for line in soup.get_text(separator="\n").split("\n"))
    return "\n".join(line for line in lines if line)


def _split_sections(text: str) -> list[FilingSection]:
    matches = list(_ITEM_PATTERN.finditer(text))
    real: list[tuple[int, str, str]] = []
    for i, m in enumerate(matches):
        next_pos = matches[i + 1].start() if i + 1 < len(matches) else len(text)
        if next_pos - m.start() > _MIN_SECTION_GAP:
            real.append((m.start(), m.group(1), m.group(2).strip()))

    sections = []
    for i, (start, item, title) in enumerate(real):
        if item not in SECTIONS_OF_INTEREST:
            continue
        end = real[i + 1][0] if i + 1 < len(real) else len(text)
        body = text[start:end].strip()
        sections.append(FilingSection(item=item, title=title, text=body))
    return sections


def fetch_latest_10k(ticker: str) -> Filing10K:
    cik, name = resolve_ticker(ticker)
    accession, filed, form, primary_doc = _latest_10k_ref(cik)
    accn_nodash = accession.replace("-", "")
    doc_url = f"https://www.sec.gov/Archives/edgar/data/{cik}/{accn_nodash}/{primary_doc}"
    html = _cached_get_text(doc_url, f"10k_{cik}_{accn_nodash}.htm")
    text = _html_to_text(html)
    sections = _split_sections(text)
    if not sections:
        raise EdgarError(f"Could not locate prose sections in {ticker}'s 10-K document.")
    return Filing10K(cik=cik, ticker=ticker.upper(), accession=accession, filed=filed,
                      form=form, doc_url=doc_url, sections=sections)
