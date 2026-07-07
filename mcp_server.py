#!/usr/bin/env python3
"""LedgerLens MCP server.

Exposes the earnings-quality screening engine to MCP clients (Claude Desktop,
Claude Code, any agent). All numbers are computed deterministically from SEC
EDGAR XBRL filings and carry citations — the calling agent narrates; this
server never invents figures and never calls an LLM itself.

Run (stdio):  .venv/bin/python mcp_server.py
"""

from __future__ import annotations

import json
from enum import Enum
from typing import Optional

from pydantic import BaseModel, ConfigDict, Field
from mcp.server.fastmcp import FastMCP

from app.edgar import EdgarError, fetch_annual_series
from app.metrics import run_screen

mcp = FastMCP("ledgerlens_mcp")

DISCLAIMER = ("Statistical screens flag patterns, not conclusions — a flag is a "
              "reason to read the filing. Not investment advice.")


class ResponseFormat(str, Enum):
    MARKDOWN = "markdown"
    JSON = "json"


class ScreenInput(BaseModel):
    """Input for a single-company earnings-quality screen."""
    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")

    ticker: str = Field(..., description="US-listed ticker symbol, e.g. 'AAPL', 'NVDA'",
                        min_length=1, max_length=6)
    response_format: ResponseFormat = Field(
        default=ResponseFormat.MARKDOWN,
        description="'markdown' for a compact human-readable report; 'json' for the "
                    "full structured report including per-year metrics and Beneish components")


class CompareInput(BaseModel):
    """Input for a peer-group earnings-quality comparison."""
    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")

    tickers: list[str] = Field(..., description="2-8 US-listed tickers to compare, "
                               "e.g. ['KO', 'PEP', 'MNST']", min_length=2, max_length=8)


def _screen(ticker: str) -> dict:
    return run_screen(fetch_annual_series(ticker))


def _to_markdown(rep: dict) -> str:
    y = rep["years"][-1]
    fmt_pct = lambda v: f"{v:.1%}" if v is not None else "n/a"   # noqa: E731
    fmt_x = lambda v: f"{v:.2f}x" if v is not None else "n/a"    # noqa: E731
    lines = [
        f"# {rep['company']} ({rep['ticker']}) — Earnings Quality: {rep['grade']} ({rep['score']}/100)",
        f"Latest fiscal year: {y['label']} · {len(rep['years'])} years analyzed · CIK {rep['cik']}",
        "",
        f"- Cash conversion (CFO/NI): {fmt_x(y['cash_conversion'])}",
        f"- Sloan accruals ratio: {fmt_pct(y['accruals_ratio'])}",
        f"- Revenue growth: {fmt_pct(y['revenue_growth'])} · Receivables growth: {fmt_pct(y['receivables_growth'])}",
        f"- Gross margin: {fmt_pct(y['gross_margin'])} · DSO: "
        + (f"{y['dso']:.0f} days" if y.get("dso") is not None else "n/a"),
        f"- Beneish M-Score: "
        + (f"{y['m_score']:.2f} ({y.get('m_score_model')}, threshold -1.78)"
           if y.get("m_score") is not None else "insufficient disclosure"),
        "",
        "## Red flags" if rep["red_flags"] else "## Red flags: none triggered",
    ]
    for f in rep["red_flags"]:
        lines.append(f"- **[{f['severity'].upper()}] {f['title']}** — {f['detail']}")
        seen = set()
        for c in f.get("citations", []):
            if c["url"] not in seen and len(seen) < 2:
                seen.add(c["url"])
                lines.append(f"  - source: {c['form']} filed {c['filed']}: {c['url']}")
    if rep["green_flags"]:
        lines.append("\n## Strengths")
        lines.extend(f"- **{f['title']}** — {f['detail']}" for f in rep["green_flags"])
    if rep.get("coverage_note"):
        lines.append(f"\nNote: {rep['coverage_note']}")
    lines.append(f"\n_{DISCLAIMER}_")
    return "\n".join(lines)


@mcp.tool(
    name="ledgerlens_screen_ticker",
    annotations={
        "title": "Earnings-Quality Screen",
        "readOnlyHint": True,
        "destructiveHint": False,
        "idempotentHint": True,
        "openWorldHint": True,
    },
)
def ledgerlens_screen_ticker(params: ScreenInput) -> str:
    """Run a forensic earnings-quality screen on a US-listed company.

    Computes accrual quality (Sloan accruals ratio, CFO/NI cash conversion),
    revenue quality (receivables vs revenue growth, DSO trend), margin
    integrity, and the Beneish M-Score across the last ~5 fiscal years from
    SEC EDGAR 10-K XBRL data. Returns a composite grade (A-F), red/green
    flags, and SEC filing citations for every flagged number. Nothing is
    estimated: metrics a filer does not disclose are omitted.

    Args:
        params (ScreenInput):
            - ticker (str): US-listed ticker, e.g. 'AAPL'. Covers domestic 10-K
              filers and foreign 20-F filers under IFRS (e.g. INFY, SAP, TM);
              figures are in the filer's reporting currency (see 'currency').
              Some foreign ADRs submit no XBRL to EDGAR and cannot be screened.
            - response_format: 'markdown' (compact report, default) or 'json'
              (full per-year metric series and Beneish components).

    Returns:
        str: Markdown report, or JSON with schema:
        {ticker, company, cik, score (0-100), grade (A-F),
         years: [{label, fy_end, revenue, net_income, cfo, gross_margin,
                  revenue_growth, receivables_growth, accruals_ratio,
                  cash_conversion, dso, dso_change, m_score, m_score_model,
                  beneish: {dsri, gmi, aqi, sgi, depi, sgai, lvgi, tata}}],
         red_flags/green_flags: [{severity, title, detail,
                                  citations: [{form, filed, url}]}],
         coverage_note}
        On failure: "Error: <reason>".

    Examples:
        - "Is NVDA's earnings growth backed by cash?" -> ticker='NVDA'
        - "Full metric history for KO" -> ticker='KO', response_format='json'
        - Don't use for banks/insurers (accrual screens are not meaningful
          for financial companies) or non-US filers.
    """
    try:
        rep = _screen(params.ticker)
    except EdgarError as e:
        return f"Error: {e}"
    except Exception as e:
        return f"Error: unexpected failure screening {params.ticker}: {type(e).__name__}: {e}"
    if params.response_format == ResponseFormat.JSON:
        rep["disclaimer"] = DISCLAIMER
        return json.dumps(rep, default=str)
    return _to_markdown(rep)


@mcp.tool(
    name="ledgerlens_compare_peers",
    annotations={
        "title": "Compare Earnings Quality Across Peers",
        "readOnlyHint": True,
        "destructiveHint": False,
        "idempotentHint": True,
        "openWorldHint": True,
    },
)
def ledgerlens_compare_peers(params: CompareInput) -> str:
    """Compare earnings quality across 2-8 US-listed companies.

    Screens each ticker and returns a ranked markdown table (best score first)
    with grade, composite score, cash conversion, accruals ratio, Beneish
    M-Score, and red-flag count for the latest fiscal year of each company.
    Use ledgerlens_screen_ticker for the detailed single-company report.

    Args:
        params (CompareInput):
            - tickers (list[str]): 2-8 tickers, e.g. ['KO','PEP','MNST'].

    Returns:
        str: Markdown table ranked by score; tickers that fail to screen are
        listed underneath with the error reason.
    """
    rows, errors = [], []
    for t in params.tickers:
        try:
            rep = _screen(t)
            y = rep["years"][-1]
            rows.append({
                "ticker": rep["ticker"], "grade": rep["grade"], "score": rep["score"],
                "fy": y["label"],
                "cc": y.get("cash_conversion"), "acc": y.get("accruals_ratio"),
                "ms": y.get("m_score"), "flags": len(rep["red_flags"]),
            })
        except Exception as e:
            errors.append(f"- {t.upper()}: {e}")
    rows.sort(key=lambda r: r["score"], reverse=True)

    fmt = lambda v, spec: format(v, spec) if v is not None else "n/a"  # noqa: E731
    lines = ["| Ticker | FY | Grade | Score | Cash conv. | Accruals | M-Score | Red flags |",
             "|---|---|---|---|---|---|---|---|"]
    for r in rows:
        lines.append(f"| {r['ticker']} | {r['fy']} | {r['grade']} | {r['score']} "
                     f"| {fmt(r['cc'], '.2f')} | {fmt(r['acc'], '.1%')} "
                     f"| {fmt(r['ms'], '.2f')} | {r['flags']} |")
    if errors:
        lines.append("\nCould not screen:")
        lines.extend(errors)
    lines.append(f"\n_{DISCLAIMER}_")
    return "\n".join(lines)


if __name__ == "__main__":
    mcp.run()
