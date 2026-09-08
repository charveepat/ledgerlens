# LedgerLens

**Forensic earnings-quality screens for US-listed companies, every number cited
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

Then ask it a question in plain English and get an answer grounded in the
actual 10-K text, cited by Item section:

> **Q: What does the company say about foreign currency risk?**
> Apple faces substantial foreign exchange exposure across multiple
> dimensions (Item 1A, Risk Factors, Item 7A, Market Risk)... Using a
> Value-at-Risk model with 95% confidence, Apple estimates a maximum one-day
> loss of $590 million (2025)... (Item 7A)

## Does it work?

Yes, tested against SEC enforcement history. Full methodology and results in
[METHODOLOGY.md](METHODOLOGY.md).

**Short version:** I ran LedgerLens in time-travel mode against 67 companies
that the SEC later charged with accounting violations (Accounting & Auditing
Enforcement Releases, 2012–2026), using only pre-enforcement filing data. I
also ran it against 87 large-cap controls never named in an AAER.

After classifying all 67 cases by charge type:

| Case type | n | Sensitivity |
|---|---|---|
| **Earnings manipulation** (revenue inflation, accrual fraud, expense misstatement) | 29 | **55%** |
| FCPA / bribery | 17 | 29% |
| Internal controls / disclosure failures | 17 | 24% |
| **All 67 cases (mixed)** | 67 | 40% |

The screen is designed to catch accrual-side manipulation, FCPA and
controls-only cases shouldn't fire accrual signals, and they largely don't.
On the cases that matter: **55% sensitivity, 21% false-alarm rate, ~2.6×
lift over baseline**, with a median **3-year lead time** before enforcement.

The detection rule (weighted flag-years score ≥ 2 across a 5-year window)
was validated out-of-sample via repeated 5-fold cross-validation (100 folds):
sensitivity and lift held within rounding of the in-sample figures.

A flag is a reason to read the filing, not a verdict. See [METHODOLOGY.md](METHODOLOGY.md)
for all thresholds, formulas, and known limitations.

## Why I built this

I've never worked in equity research. I come from FP&A, and I kept reading about
how forensic analysts catch earnings trouble before the market does, accruals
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

No API keys, accounts, or paid data needed for screening, SEC EDGAR is free.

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
returns deterministic, filing-cited data, the calling agent does the narration,
so it can't misquote a number that isn't in a 10-K.

## RAG: ask the filing a question

Beyond the structured XBRL screen, LedgerLens now indexes the prose of a
company's latest 10-K (Business, Risk Factors, MD&A, Market Risk) so you can
ask it open-ended questions instead of only reading computed ratios.

Pipeline: fetch the filing HTML from EDGAR → strip it to clean text → split
into real sections (a gap-based heuristic tells the actual "Item 1A. Risk
Factors" body apart from its one-line table-of-contents entry) → chunk into
~180-word overlapping windows → embed each chunk locally with Chroma's bundled
all-MiniLM-L6-v2 ONNX model (no embedding API, no extra cost) → store in a
persistent Chroma collection on disk, one per (ticker, filing accession) →
at query time, retrieve the top-5 most relevant chunks → Claude answers using
*only* those excerpts, citing which Item section backs each claim, and admits
when the filing doesn't address the question.

Try it: run a screen, then ask something like *"How does management describe
the trend in gross margin?"* or *"What supply chain risks does the company
flag?"* in the "Ask the filing" box. Same budget guardrails as the AI
narrative, every call logged to the shared spend ledger.

## How it works

```
app/edgar.py        ticker → CIK → XBRL companyfacts (US-GAAP + IFRS) → annual
                    series + citations, in the filer's reporting currency
app/metrics.py       deterministic metrics, red/green flags, composite 0-100 score
app/narrative.py     analyst summary: free template, or Claude (budget-guarded)
app/filing_text.py   fetches the latest 10-K document, splits it into real prose sections
app/rag.py           chunks + embeds filing text into Chroma, answers questions grounded in retrieval
app/main.py          FastAPI: /api/screen/{ticker}, /api/ask/{ticker}, /api/spend, static UI
app/static/          single-page report UI
mcp_server.py        MCP stdio server for agent clients
tests/               offline tests on synthetic filings and synthetic filing text
```

Design choices worth knowing:

- **Omit, never estimate.** If a filer doesn't disclose a concept under a
  recognized tag, the affected metric is dropped and the report says so.
- **Tag-fallback with merging.** Filers switch XBRL tags across years (ASC 606
  adoption, taxonomy updates); series are merged priority-first across fallback
  tags so a tag switch doesn't blank out history.
- **A high-severity flag caps the grade at B.** No amount of offsetting
  strengths lets a company with a major flag screen as an A.
- **Weighted flag-years rule.** Beyond single-year flags, LedgerLens scores
  the full 5-year window: 1.0 per high-severity year + 0.5 per medium-severity
  year. A persistent pattern (score ≥ 2) is flagged separately, this is the
  rule validated against SEC AAER cases (see [METHODOLOGY.md](METHODOLOGY.md)).
- **LLM cost guardrails.** Every narrative call is logged to a local spend
  ledger with token counts and dollar cost, and generation hard-stops at the
  configured budget (`SPEND_LIMIT_USD` in `app/narrative.py`).

## Testing

```bash
.venv/bin/pytest
```

The suite runs entirely offline against synthetic filings, a clean cash
generator and a high-accrual archetype, and asserts flags, thresholds, grade
caps, citation presence, and the M-Score model fallback.

## Deploying live (Render free tier)

`render.yaml` is included for a one-click Render deploy:

1. Push this repo to GitHub.
2. On [render.com](https://render.com), New → Blueprint → select the repo.
   Render reads `render.yaml` and provisions the web service automatically.
3. In the service's Environment tab, set `ANTHROPIC_API_KEY` and
   `LEDGERLENS_CONTACT` (both are marked `sync: false` in the blueprint, so
   Render prompts for them instead of reading them from the repo, the `.env`
   file itself is gitignored and never uploaded).
4. Deploy. First request per ticker will be a little slower (cold start +
   first-time filing fetch/embedding); subsequent requests are fast.

Free tier spins down on inactivity, so the first hit after idle time will
have a ~30-60s cold start, expected behavior, not a bug.

## Known limitations (v1)

- Annual (10-K / 20-F) data only, quarterly screening is the next milestone.
- Covers US-GAAP filers and foreign 20-F filers under IFRS (Indian ADRs like
  Infosys, plus SAP, Toyota, etc.), reported in the filer's own currency. Some
  foreign ADRs (e.g. certain banks) submit no XBRL to EDGAR and can't be
  screened. Native BSE/NSE coverage is on the roadmap.
- Accrual-based screens are not meaningful for banks and insurers.
- Statistical screens have false positives by design: hypergrowth companies
  trip Beneish-style signals. A flag is a reason to read the filing, not a
  conclusion about the company.
- RAG answers are only as good as the retrieved excerpts, always cited, but
  as with any retrieval system, an obliquely-phrased question can miss the
  right chunk. The system says so rather than guessing.

## What this proves

- An accounting research literature (Sloan accruals, Beneish M-Score, cash conversion) turned into a tool that runs on live SEC data, with every number traceable to the filing it came from.
- Grounding as a design rule: the language model never sees a figure the pipeline did not compute.
- The same discipline, evidence first and citation always, is the one used in my model-risk research.

## Disclaimer

LedgerLens is a research and educational tool, not investment advice.

## License

AGPL-3.0, see [LICENSE](LICENSE). This repo is the open core: the screening engine, EDGAR client, metrics, and RAG layer are fully open source, including if run as a network service (the AGPL's core condition). Future paid-tier features (the deep-dive investigator agent, hosted monitoring/alerts) are planned as separate, closed components layered on top of this open core, not a relicensing of what's here.
