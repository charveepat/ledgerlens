# LedgerLens

**Forensic earnings-quality screens for US-listed companies — every number cited
to the SEC filing it came from.**

Type a ticker → a scored report in seconds: Sloan accruals, cash conversion,
receivables-vs-revenue divergence, DSO trend, gross-margin integrity, and the
Beneish M-Score (8-variable, with the recognized 5-variable reduced model as
fallback). Each red flag links to the exact 10-K it was computed from.

```
| Ticker | FY     | Grade | Score | Cash conv. | Accruals | M-Score | Red flags |
|--------|--------|-------|-------|------------|----------|---------|-----------|
| AAPL   | FY2025 | A     | 100   | 1.00       | 0.1%     | -2.29   | 0         |
| MSFT   | FY2025 | A     | 100   | 1.34       | -6.1%    | -2.83   | 0         |
| KO     | FY2025 | B     | 79    | 0.57       | 5.6%     | -2.32   | 1         |
| NVDA   | FY2026 | C     | 64    | 0.86       | 10.9%    | -1.15   | 2         |
```

## Why I built this

I've never worked in equity research. I come from FP&A, and I kept reading about
how forensic analysts catch earnings trouble before the market does — accruals
running ahead of cash, receivables outpacing revenue. I wanted to know whether
someone outside that world could build the tool instead of just reading about it.

The design conviction that came out of it: **in finance, the AI must never be
the source of a number.** LedgerLens computes every metric deterministically
from audited XBRL filings; the optional LLM layer only narrates figures the
engine already verified and cited. An analysis you can't audit back to a filing
is an opinion, not a screen.

## Quickstart

```bash
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
cp .env.example .env          # set LEDGERLENS_CONTACT (SEC asks for a contact
                              # in the User-Agent); API key only for AI narrative
.venv/bin/uvicorn app.main:app --port 8742
# open http://localhost:8742 and type a ticker
```

No API keys, accounts, or paid data needed for screening — SEC EDGAR is free.

## MCP server (agent integration)

LedgerLens is callable by any MCP client (Claude Desktop, Claude Code, agents):

```json
"mcpServers": {
  "ledgerlens": {
    "command": "<repo>/.venv/bin/python",
    "args": ["<repo>/mcp_server.py"]
  }
}
```

Tools: `ledgerlens_screen_ticker` (single-company screen, markdown or full JSON)
and `ledgerlens_compare_peers` (ranked comparison of 2–8 tickers). The server
returns deterministic, filing-cited data — the calling agent does the narration,
so it can't misquote a number that isn't in a 10-K.

## How it works

```
app/edgar.py      ticker → CIK → XBRL companyfacts → annual series + citations
app/metrics.py    deterministic metrics, red/green flags, composite 0-100 score
app/narrative.py  analyst summary: free template, or Claude (budget-guarded)
app/main.py       FastAPI: /api/screen/{ticker}, /api/spend, static UI
app/static/       single-page report UI
mcp_server.py     MCP stdio server for agent clients
tests/            offline metrics tests on synthetic filings
```

Design choices worth knowing:

- **Omit, never estimate.** If a filer doesn't disclose a concept under a
  recognized tag, the affected metric is dropped and the report says so.
- **Tag-fallback with merging.** Filers switch XBRL tags across years (ASC 606
  adoption, taxonomy updates); series are merged priority-first across fallback
  tags so a tag switch doesn't blank out history.
- **A high-severity flag caps the grade at B.** No amount of offsetting
  strengths lets a company with a major flag screen as an A.
- **LLM cost guardrails.** Every narrative call is logged to a local spend
  ledger with token counts and dollar cost, and generation hard-stops at the
  configured budget (`SPEND_LIMIT_USD` in `app/narrative.py`).

## Testing

```bash
.venv/bin/pytest
```

The suite runs entirely offline against synthetic filings — a clean cash
generator and a high-accrual archetype — and asserts flags, thresholds, grade
caps, citation presence, and the M-Score model fallback.

## Known limitations (v1)

- Annual (10-K) data only — quarterly screening is the next milestone.
- US-GAAP filers only; foreign IFRS filers are not supported.
- Accrual-based screens are not meaningful for banks and insurers.
- Statistical screens have false positives by design: hypergrowth companies
  trip Beneish-style signals. A flag is a reason to read the filing, not a
  conclusion about the company.

## Disclaimer

LedgerLens is a research and educational tool, not investment advice.

## License

MIT — see [LICENSE](LICENSE).
