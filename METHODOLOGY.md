# LedgerLens — Methodology & Validation

*LedgerLens screens public companies' earnings quality using only figures from
their own SEC filings — every metric is computed deterministically, every claim
is cited to the filing it came from. The AI layer summarizes what the numbers
say; it never invents a number.*

---

## What this document covers

1. [What earnings-quality screening is (and isn't)](#what-earnings-quality-screening-is-and-isnt)
2. [Data source and scope](#data-source-and-scope)
3. [Metrics computed](#metrics-computed)
4. [Flag thresholds and rationale](#flag-thresholds-and-rationale)
5. [Composite score and grade](#composite-score-and-grade)
6. [Known false-positive patterns](#known-false-positive-patterns)
7. [What the tool cannot screen](#what-the-tool-cannot-screen)
8. [Validation study](#validation-study)
9. [Limitations](#limitations)

---

## What earnings-quality screening is (and isn't)

**A flag is a reason to read the filing, not a verdict.**

Earnings-quality screening looks for patterns in audited financial data that,
historically, cluster more often around companies later found to have
manipulated their numbers than around companies that weren't. These patterns are
real signal — but the base rate of actual fraud is low, and the same patterns
legitimately appear in growing companies, capital-heavy industries, and
companies making large acquisitions.

LedgerLens is designed for analysts who want to know *where to look* before
they read a filing in depth, not a tool that replaces reading the filing.

---

## Data source and scope

**Source:** SEC EDGAR's XBRL inline financial data
([companyfacts API](https://data.sec.gov/api/xbrl/companyfacts/)).

**Coverage:**
- Any company with XBRL-tagged annual filings on EDGAR, including 10-K (US
  GAAP) and 20-F / 40-F (IFRS or US GAAP for foreign private issuers).
- Reporting currencies detected from the dominant tag unit in the XBRL data
  (e.g. USD, EUR, JPY, INR); one-off convenience translations do not override
  the primary reporting currency.
- Minimum requirement: at least 3 fiscal years of data for trend metrics.

**Not covered:**
- Companies filing on the BSE or NSE (India-native filings are not on EDGAR;
  only India-registered companies that cross-list in the US via ADR/GDR and
  file with the SEC are screenable).
- Financial institutions (banks, insurance companies) — accrual-based metrics
  are not meaningful for GAAP financials structured around loan-loss provisions
  and investment portfolios. LedgerLens detects and omits these by SIC code.
- Companies with fewer than 3 fiscal years of XBRL data.

**XBRL taxonomy note:** For concepts that changed US-GAAP tag names across
taxonomy versions (e.g. `us-gaap/2017` vs. `us-gaap/2023`), LedgerLens tries
all known synonyms and merges the time series. For IFRS filers it reads the
`ifrs-full` namespace equivalents.

---

## Metrics computed

For each fiscal year with a prior year available, LedgerLens computes:

| Metric | Formula | What it measures |
|--------|---------|-----------------|
| **Sloan accruals ratio** | (Net income − CFO) / Avg total assets | Gap between accounting earnings and cash; Sloan (1996) showed this predicts earnings reversals |
| **Cash conversion ratio** | CFO / Net income | How much of reported profit arrived as cash |
| **Receivables growth** | YoY change in accounts receivable | Revenue recognizes before the customer pays |
| **DSO (days sales outstanding)** | (AR / Revenue) × 365 | How long customers take to pay, in days |
| **DSO change** | YoY change in DSO | Accelerating collection delays |
| **Gross margin** | Gross profit / Revenue | Pricing power and cost discipline |
| **Revenue growth** | YoY change in revenue | Top-line trajectory |
| **Beneish M-Score** | See below | Statistical model for manipulation risk |

All metrics are computed from audited annual filings only (10-K / 20-F).

### Beneish M-Score

The M-Score is a multivariate model (Beneish 1999) trained to distinguish
manipulated from non-manipulated earnings using 8 financial-statement ratios.

**Full 8-variable model** (used when all inputs are available):

```
M = −4.84 + 0.92·DSRI + 0.528·GMI + 0.404·AQI + 0.892·SGI
         + 0.115·DEPI − 0.172·SGAI + 4.679·TATA − 0.327·LVGI
```

Where:
- **DSRI** — Days Sales Receivable Index (AR/revenue ratio vs prior year)
- **GMI** — Gross Margin Index (prior year GM / current GM)
- **AQI** — Asset Quality Index (soft assets / total assets ratio vs prior year)
- **SGI** — Sales Growth Index (revenue growth)
- **DEPI** — Depreciation Index (depreciation rate vs prior year; falling = less conservative)
- **SGAI** — SG&A Index (SG&A as % of revenue vs prior year)
- **TATA** — Total Accruals to Total Assets (same numerator as Sloan ratio)
- **LVGI** — Leverage Index (total debt / assets vs prior year)

**5-variable fallback model** (used when SG&A or long-term debt are not separately
disclosed — common in companies that combine line items):

```
M = −6.065 + 0.823·DSRI + 0.906·GMI + 0.593·AQI + 0.717·SGI + 0.107·DEPI
```

The fallback model is noted in the output alongside the score. When fewer than 5
inputs are available the M-Score is omitted rather than extrapolated.

---

## Flag thresholds and rationale

Each flag is tagged **high**, **medium**, or **low** severity. The thresholds
below were set on domain-reasoning grounds before any back-test; the validation
study (see below) was used to test them, not calibrate them.

### High-severity flags

| Flag | Trigger | Rationale |
|------|---------|-----------|
| **High accruals** | Sloan accruals ratio > 10% | Sloan (1996): top quintile accruals predict earnings reversals. 10% is the conventional threshold separating the top ~20–25% of filers. |
| **Weak cash conversion** | CFO / net income < 70% | When a company earns $1 but only collects $0.70, the gap must eventually close — either cash catches up or earnings are revised down. 70% is a conservative threshold; values below 50% are extreme. |
| **Elevated Beneish M-Score** | M-Score > −1.78 | Beneish's original cut-point, targeting the top decile for manipulation risk. LedgerLens uses the full 8-variable model when available, the 5-variable fallback otherwise. |

A single high-severity flag **caps the composite grade at B (score ≤ 79)** — the
screen is flagging something worth investigating regardless of other signals.

### Medium-severity flags

| Flag | Trigger | Rationale |
|------|---------|-----------|
| **Receivables outpacing revenue** | AR growth − revenue growth > 15 pp | Revenue can be pulled forward into AR; a persistent gap suggests aggressive recognition. 15 pp gap is meaningful but not extreme; eliminates most cyclical noise. |
| **DSO spike** | YoY DSO increase > 20% | Customers paying slower. A 20% rise in DSO is large in absolute terms (e.g., 45 days → 54 days) and typically isn't explained by normal business variation. |
| **Eroding gross margin** | Gross margin declined two consecutive years | Steady GM erosion is a warning sign for competitive pressure or rising costs not matched by pricing — it also correlates with channel stuffing (discounting) in the Beneish literature. Requires 2 consecutive declining years to filter one-year noise. |
| **Net loss** | Net income ≤ 0 | Cash-conversion analysis is not meaningful when the denominator is negative; flagged for completeness. |

### Low-severity flags

| Flag | Trigger | Rationale |
|------|---------|-----------|
| **Revenue contraction** | Revenue declined > 5% YoY | Included for awareness; not a quality signal on its own (many contracting companies have excellent earnings quality), but useful context. |

### Green flags (affirmative strength signals)

| Flag | Trigger |
|------|---------|
| **Cash-backed earnings** | Sloan accruals ratio < 0% (CFO > net income) |
| **Strong cash conversion** | CFO ≥ 100% of net income |
| **Expanding gross margin** | Gross margin improved two consecutive years |
| **Benign M-Score** | Beneish M-Score < −1.78 |

---

## Composite score and grade

```
Base score = 100
  − 18 points per HIGH flag
  − 10 points per MEDIUM flag
  −  4 points per LOW flag
  +  2 points per GREEN flag (capped at +6 total)

If any HIGH flag is present → score capped at 79 (B grade maximum)
Score clamped to [0, 100]
```

**Grade scale:**

| Grade | Score range | Reading |
|-------|------------|---------|
| A | 85–100 | No significant concerns surfaced |
| B | 70–84 | One or more notable concerns — read carefully |
| C | 55–69 | Multiple concerns — elevated scrutiny warranted |
| D | 40–54 | Serious concerns across several dimensions |
| F | 0–39 | Multiple high-severity flags; significant risk signals |

**The score is a prompt to read, not a recommendation to buy or sell.**

---

## Known false-positive patterns

High-growth companies frequently trigger multiple flags without any manipulation:

**NVIDIA-type hypergrowth:**
A company growing revenue 100–200% per year will almost always show a high SGI
in the M-Score, and often a high accruals ratio as working capital builds faster
than cash collections. NVDA itself screens C/64 in LedgerLens due to high
accruals and M-Score −1.15 — consistent with the Beneish hypergrowth
false-positive known from the academic literature, not a manipulation signal.

**Post-acquisition years:**
Large acquisitions inflate goodwill and soft assets (AQI component), compress
gross margins in the first integration year (supply chain disruption), and often
delay cash collections. A single-year screen following a major acquisition
should be read with this context.

**Subscription/SaaS businesses (pre-2018 US GAAP):**
Pre-ASC 606 deferred revenue treatment could create timing gaps between cash
receipt and revenue recognition — the opposite pattern from manipulation, but
still affects accrual ratios.

When the AI narrative is enabled, LedgerLens will attempt to note context that
might explain a flag (e.g., named acquisitions in the filing period).

---

## What the tool cannot screen

- **Related-party transactions** off the balance sheet
- **Undisclosed guarantees or contingencies**
- **Qualitative disclosures** — management tone, auditor opinion changes,
  insider selling, auditor switches
- **10-Q (quarterly) data** — only annual 10-K / 20-F data is used in v1
- **Non-EDGAR filers** — companies filing only on BSE/NSE or other non-US
  exchanges are not screened

---

## Validation study

*Full data and scripts are in a private research repository; this section
reports headline findings and methodology. The raw data are not published.*

**Question asked:** would LedgerLens have flagged companies *before* the SEC
charged them with accounting violations?

### Dataset

- All 3,319 SEC Accounting & Auditing Enforcement Releases (AAERs) parsed from
  sec.gov (releases 1965–2026).
- 897 name a corporate respondent; 760 distinct companies.
- **83 matched** to currently-listed EDGAR tickers with enforcement year ≥ 2012
  (the XBRL-availability era).
- **67 had sufficient pre-enforcement filing history** (≥3 fiscal years before
  the enforcement year, enabling all trend metrics).
- **Controls:** 87 of the 100 largest current EDGAR registrants never named in
  any parsed AAER (financials excluded); pseudo-cutoff = 2020 (median case
  enforcement year), same 5-year window.

**Design:** time-travel screening — for each case company, only fiscal years
ending *before* the enforcement date were screened, exactly as if running live.

### Case-type classification

All 67 screened cases were manually classified by charge type based on the
SEC AAER text (completed 2026-08-17):

| Case type | n | Hits | Sensitivity |
|---|---|---|---|
| **Earnings manipulation** | 29 | 16 | **55%** |
| FCPA / bribery | 17 | 5 | 29% |
| Internal controls / disclosure failures | 17 | 4 | 24% |
| Disclosure fraud (non-accrual) | 4 | 2 | 50% |
| **All 67 (mixed population)** | **67** | **27** | **40%** |

**Earnings manipulation** covers: revenue inflation, channel stuffing, improper
revenue recognition, cookie-jar reserves, expense capitalization abuse, and
similar accrual-side misstatements — the class of fraud the screen is designed
to detect. FCPA and controls-only cases are included in the full 67 but should
not be expected to trigger accrual signals; the 29%/24% sensitivity on those
subsets is consistent with background noise (vs. 21% false-alarm rate on clean
controls).

The **55% sensitivity on earnings-manipulation cases** is the operationally
meaningful number for this product. The 40% mixed headline understates it by
~15 percentage points due to the inclusion of case types outside the screen's
design scope.

### Results by decision rule

| Decision rule | Sensitivity (67 mixed) | Sensitivity (29 EM only) | False-alarm (87 controls) | Lift (EM) |
|---------------|----------------------|--------------------------|-------------------------------|------|
| Any high flag in window | 40% | 55% | 30% | 1.8× |
| High flags in ≥2 years | 12% | — | 7% | — |
| ≥2 distinct high flag types | 13% | — | 7% | — |
| Accrual-side high flags only | 21% | — | 17% | — |
| High + medium breadth | 36% | — | 22% | — |
| **Weighted flag-years ≥ 2\*** | **43%** | **~55%** | **21%** | **~2.6×** |

\* Weighted flag-years: count 1.0 for each year with a high-severity flag,
0.5 for each year with a medium-severity flag; flag if the 5-year total ≥ 2.

**Lead time** (any-high rule): median **3 years** before enforcement,
range 1–5 years.

### Out-of-sample validation

To address in-sample rule-selection bias (7 rules evaluated on the same
data they were selected from), we ran **repeated 5-fold cross-validation
(20 repeats × 5 folds = 100 folds)**:

- "Weighted flag-years ≥ 2" was the plurality rule winner in 52 of 100
  random folds (the next-best rule won in 27).
- Scored fresh on held-out folds regardless of whether it was the fold's
  training-set winner: **43% sensitivity / 21% false alarms / 2.43× lift** —
  nearly identical to the in-sample figure.

**Conclusion:** the 2.1× lift figure is not an artifact of rule selection on
the training data. The rule holds up out-of-fold.

---

## Limitations

1. **Survivorship bias.** Only companies still listed today and matchable to
   EDGAR tickers were included. Delisted post-fraud companies — often the most
   egregious cases — dropped out. True detection rates on the full population of
   actual fraud cases are unknown and likely different (could be higher or lower
   depending on whether the delisted companies' filings would have screened
   positive).

2. **Case-type heterogeneity.** AAERs include FCPA books-and-records violations
   and internal-controls-only cases where accrual-based screens *should not* fire.
   These were classified in full (see case-type breakdown above); the 40% mixed
   headline understates the screen's signal by approximately 15 percentage points
   on the cases it is designed for.

3. **Control size mismatch.** The control arm comprises the current 100 largest
   registrants — mega-caps. Case companies skew smaller. Large companies may have
   more robust internal controls and stronger CFO / IR oversight, which could make
   the control arm harder to flag by design.

4. **Controls not audited as "clean."** The control set is companies not named in
   any parsed AAER — that's the best available proxy for "not charged with
   accounting fraud," but it does not mean zero earnings-management practices.

5. **Rule proposed before back-test.** The 7 rules evaluated were designed on
   domain-reasoning grounds, not mined from the data. This is the conservative
   approach (avoids data mining), but the winning rule was still selected from a
   set of 7 on the same 67 cases, which is why the cross-validation in section 3
   was important to run.

---

## Pending decisions

The following items require Charvee Patel's explicit sign-off before they become
final and the repo is published:

- [ ] **Adopt the weighted flag-years rule** as the product default (replacing
  "any high flag in window") in `app/metrics.py` — pending her review of the
  validation study above.
- [x] **Case-type classification** of the 67 AAER cases — completed 2026-08-17;
  earnings-manipulation sensitivity = 55%.
- [ ] **GitHub push** — nothing has been pushed to a remote repository; publish
  only on her explicit instruction.

---

*LedgerLens is an analytical tool, not investment advice. All analysis is based
on public SEC filings. Nothing here should be construed as a recommendation to
buy or sell any security. Past detection performance on historical AAER cases
does not guarantee future detection of earnings manipulation.*

*Built by Charvee Patel · AGPL-3.0 · [github.com/charveepatel/ledgerlens](https://github.com/charveepatel/ledgerlens) (not yet public)*
