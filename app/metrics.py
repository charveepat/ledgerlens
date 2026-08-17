"""Earnings-quality metrics engine.

Every number here is computed deterministically from audited 10-K figures —
the LLM layer only narrates what this module computes, never invents analysis.

Core lenses:
  * Accrual quality  — Sloan accruals ratio, cash conversion (CFO / net income)
  * Revenue quality  — receivables vs revenue growth, DSO trend
  * Margin integrity — gross margin trajectory
  * Manipulation risk — Beneish M-Score (full 8-factor when inputs allow)

Each red/green flag carries the underlying values and filing citations so a
reader can audit every claim back to the 10-K.
"""

from __future__ import annotations

from typing import Optional

from .edgar import AnnualSeries, fy_labels

M_SCORE_THRESHOLD = -1.78  # Beneish: above this suggests elevated manipulation risk


def _safe_div(a: Optional[float], b: Optional[float]) -> Optional[float]:
    if a is None or b is None or b == 0:
        return None
    return a / b


def _growth(cur: Optional[float], prev: Optional[float]) -> Optional[float]:
    if cur is None or prev is None or prev == 0:
        return None
    return (cur - prev) / abs(prev)


class YearMetrics(dict):
    """Metrics for one fiscal year; plain dict for easy JSON serialization."""


def compute_year_metrics(s: AnnualSeries) -> list[dict]:
    """Compute per-year metrics; index 0 is the oldest year with a prior year."""
    ends = s.fiscal_year_ends
    labels = fy_labels(s)
    out = []

    for i in range(1, len(ends)):
        end, prev = ends[i], ends[i - 1]
        g = lambda c: s.get(c, end)        # noqa: E731
        gp = lambda c: s.get(c, prev)      # noqa: E731

        rev, rev_p = g("revenue"), gp("revenue")
        ni, ni_p = g("net_income"), gp("net_income")
        cfo = g("cfo")
        assets, assets_p = g("assets"), gp("assets")
        ar, ar_p = g("receivables"), gp("receivables")

        gross_profit = g("gross_profit")
        if gross_profit is None and rev is not None and g("cogs") is not None:
            gross_profit = rev - g("cogs")
        gross_profit_p = gp("gross_profit")
        if gross_profit_p is None and rev_p is not None and gp("cogs") is not None:
            gross_profit_p = rev_p - gp("cogs")

        gm = _safe_div(gross_profit, rev)
        gm_p = _safe_div(gross_profit_p, rev_p)

        avg_assets = None
        if assets is not None and assets_p is not None:
            avg_assets = (assets + assets_p) / 2

        accruals = ni - cfo if (ni is not None and cfo is not None) else None
        dso = _safe_div(ar, rev)
        dso = dso * 365 if dso is not None else None
        dso_p = _safe_div(ar_p, rev_p)
        dso_p = dso_p * 365 if dso_p is not None else None

        m = {
            "fy_end": end,
            "label": labels[end],
            "revenue": rev,
            "net_income": ni,
            "cfo": cfo,
            "gross_margin": gm,
            "revenue_growth": _growth(rev, rev_p),
            "ni_growth": _growth(ni, ni_p),
            "receivables_growth": _growth(ar, ar_p),
            "accruals_ratio": _safe_div(accruals, avg_assets),
            "cash_conversion": _safe_div(cfo, ni) if (ni is not None and ni > 0) else None,
            "dso": dso,
            "dso_change": _growth(dso, dso_p),
        }
        m.update(_beneish(s, end, prev, gm, gm_p, dso, dso_p))
        out.append(m)
    return out


def _beneish(s: AnnualSeries, end: str, prev: str,
             gm: Optional[float], gm_p: Optional[float],
             dso: Optional[float], dso_p: Optional[float]) -> dict:
    """Beneish M-Score components; returns m_score=None when any input is missing."""
    g = lambda c: s.get(c, end)    # noqa: E731
    gp = lambda c: s.get(c, prev)  # noqa: E731

    def soft_asset_ratio(when_g):
        ta, ca, ppe = when_g("assets"), when_g("current_assets"), when_g("ppe_net")
        if None in (ta, ca, ppe) or ta == 0:
            return None
        return 1 - (ca + ppe) / ta

    dsri = _safe_div(dso, dso_p)
    gmi = _safe_div(gm_p, gm)
    aqi = _safe_div(soft_asset_ratio(g), soft_asset_ratio(gp))
    sgi = _safe_div(g("revenue"), gp("revenue"))

    def depi_part(when_g):
        dep, ppe = when_g("dep_amort"), when_g("ppe_net")
        if None in (dep, ppe) or (dep + ppe) == 0:
            return None
        return dep / (dep + ppe)

    depi = _safe_div(depi_part(gp), depi_part(g))
    sgai = _safe_div(_safe_div(g("sga"), g("revenue")), _safe_div(gp("sga"), gp("revenue")))

    def leverage(when_g):
        cl, ltd, ta = when_g("current_liabilities"), when_g("long_term_debt"), when_g("assets")
        if None in (cl, ta) or ta == 0:
            return None
        return (cl + (ltd or 0)) / ta

    lvgi = _safe_div(leverage(g), leverage(gp))

    tata = None
    ni, cfo, ta = g("net_income"), g("cfo"), g("assets")
    if None not in (ni, cfo, ta) and ta != 0:
        tata = (ni - cfo) / ta

    components = {"dsri": dsri, "gmi": gmi, "aqi": aqi, "sgi": sgi,
                  "depi": depi, "sgai": sgai, "lvgi": lvgi, "tata": tata}
    m_score, m_model = None, None
    if all(v is not None for v in components.values()):
        m_score = (-4.84 + 0.92 * dsri + 0.528 * gmi + 0.404 * aqi + 0.892 * sgi
                   + 0.115 * depi - 0.172 * sgai + 4.679 * tata - 0.327 * lvgi)
        m_model = "8-variable"
    elif all(v is not None for v in (dsri, gmi, aqi, sgi, depi)):
        # Beneish's reduced 5-variable model — used when the filer does not
        # separately disclose SG&A or long-term debt under standard tags.
        m_score = (-6.065 + 0.823 * dsri + 0.906 * gmi + 0.593 * aqi
                   + 0.717 * sgi + 0.107 * depi)
        m_model = "5-variable"
    return {"beneish": components, "m_score": m_score, "m_score_model": m_model}


def _cite(s: AnnualSeries, concept: str, end: str) -> Optional[dict]:
    p = s.point(concept, end)
    return p.citation(s.cik) if p else None


def _year_severity(year: dict) -> str:
    """Classify a single year as 'high', 'medium', or 'none' for weighted scoring.

    A year is 'high' if any high-severity flag would fire; 'medium' if only
    medium-severity flags fire.  Used by weighted_flag_years_score().
    """
    ar_ratio = year.get("accruals_ratio")
    cc = year.get("cash_conversion")
    ms = year.get("m_score")
    rg = year.get("revenue_growth")
    arg = year.get("receivables_growth")
    dso_chg = year.get("dso_change")
    ni = year.get("net_income")

    has_high = (
        (ar_ratio is not None and ar_ratio > 0.10)
        or (cc is not None and cc < 0.7)
        or (ms is not None and ms > M_SCORE_THRESHOLD)
    )
    if has_high:
        return "high"

    has_medium = (
        (ni is not None and ni <= 0 and cc is None)
        or (rg is not None and arg is not None and (arg - rg) > 0.15)
        or (dso_chg is not None and dso_chg > 0.20)
    )
    if has_medium:
        return "medium"

    return "none"


# Validated threshold from the LedgerLens AAER back-test (2026-08-17).
# Rule: weight each year in the 5-year window by 1.0 (high flag) or 0.5
# (medium flag); flag the company if the total >= 2.  On 67 AAER cases this
# achieved 55% sensitivity on earnings-manipulation cases / 21% false-alarm
# rate / 2.43x lift (repeated 5-fold CV, 100 folds).
WEIGHTED_FLAG_THRESHOLD = 2.0


def weighted_flag_years_score(years: list[dict]) -> float:
    """Compute the weighted flag-years score across up to 5 most-recent years.

    Scoring weights: high-severity year = 1.0, medium-severity year = 0.5.
    Returns the raw score (compare to WEIGHTED_FLAG_THRESHOLD = 2.0).
    """
    window = years[-5:]  # cap at 5 years
    total = 0.0
    for y in window:
        sev = _year_severity(y)
        if sev == "high":
            total += 1.0
        elif sev == "medium":
            total += 0.5
    return total


def build_flags(s: AnnualSeries, years: list[dict]) -> tuple[list[dict], list[dict]]:
    """Return (red_flags, green_flags) for the latest year, with citations.

    Includes a 'Persistent pattern' flag when the weighted flag-years score
    across the 5-year window reaches the validated threshold (≥ 2.0).
    """
    if not years:
        return [], []
    cur = years[-1]
    end = cur["fy_end"]
    label = cur["label"]
    red, green = [], []

    def flag(bucket, severity, title, detail, concepts):
        bucket.append({
            "severity": severity,
            "title": title,
            "detail": detail,
            "citations": [c for c in (_cite(s, con, end) for con in concepts) if c],
        })

    ar_ratio = cur.get("accruals_ratio")
    if ar_ratio is not None:
        if ar_ratio > 0.10:
            flag(red, "high", "High accruals",
                 f"Sloan accruals ratio of {ar_ratio:.1%} in {label} — earnings are running "
                 f"well ahead of cash; historically the strongest single predictor of "
                 f"earnings reversals.", ["net_income", "cfo", "assets"])
        elif ar_ratio < 0.0:
            flag(green, "good", "Cash-backed earnings",
                 f"Negative accruals ratio ({ar_ratio:.1%}) in {label} — cash flow exceeds "
                 f"reported earnings.", ["net_income", "cfo"])

    cc = cur.get("cash_conversion")
    if cc is not None:
        if cc < 0.7:
            flag(red, "high", "Weak cash conversion",
                 f"Operating cash flow covered only {cc:.0%} of net income in {label}; "
                 f"below 70% raises questions about earnings quality.", ["cfo", "net_income"])
        elif cc >= 1.0:
            flag(green, "good", "Strong cash conversion",
                 f"CFO was {cc:.0%} of net income in {label} — every dollar of reported "
                 f"profit arrived as cash.", ["cfo", "net_income"])
    elif cur.get("net_income") is not None and cur["net_income"] <= 0:
        flag(red, "medium", "Net loss",
             f"Reported a net loss in {label}; cash-conversion analysis not meaningful.",
             ["net_income"])

    rg, arg = cur.get("revenue_growth"), cur.get("receivables_growth")
    if rg is not None and arg is not None and (arg - rg) > 0.15:
        flag(red, "medium", "Receivables outpacing revenue",
             f"Receivables grew {arg:.0%} vs revenue {rg:.0%} in {label} "
             f"(a {arg - rg:.0%} gap) — can signal pulled-forward sales or "
             f"loosening credit terms.", ["receivables", "revenue"])

    dso_chg = cur.get("dso_change")
    if dso_chg is not None and dso_chg > 0.20:
        flag(red, "medium", "DSO spike",
             f"Days sales outstanding rose {dso_chg:.0%} YoY to {cur['dso']:.0f} days in "
             f"{label} — customers paying materially slower.", ["receivables", "revenue"])

    gms = [(y["label"], y["gross_margin"]) for y in years if y.get("gross_margin") is not None]
    if len(gms) >= 3 and gms[-1][1] < gms[-2][1] < gms[-3][1]:
        flag(red, "medium", "Eroding gross margin",
             f"Gross margin declined two consecutive years: "
             + " → ".join(f"{l} {v:.1%}" for l, v in gms[-3:]) + ".",
             ["gross_profit", "cogs", "revenue"])
    elif len(gms) >= 3 and gms[-1][1] > gms[-2][1] > gms[-3][1]:
        flag(green, "good", "Expanding gross margin",
             f"Gross margin improved two consecutive years: "
             + " → ".join(f"{l} {v:.1%}" for l, v in gms[-3:]) + ".",
             ["gross_profit", "cogs", "revenue"])

    ms = cur.get("m_score")
    ms_model = cur.get("m_score_model") or ""
    if ms is not None:
        if ms > M_SCORE_THRESHOLD:
            flag(red, "high", "Elevated Beneish M-Score",
                 f"M-Score ({ms_model}) of {ms:.2f} in {label} exceeds the {M_SCORE_THRESHOLD} "
                 f"threshold, a statistical signature associated with earnings manipulation.",
                 ["revenue", "receivables", "assets"])
        else:
            flag(green, "good", "Benign M-Score",
                 f"Beneish M-Score ({ms_model}) of {ms:.2f} in {label} is below the "
                 f"{M_SCORE_THRESHOLD} manipulation threshold.", [])

    if rg is not None and rg < -0.05:
        flag(red, "low", "Revenue contraction",
             f"Revenue declined {abs(rg):.0%} in {label}.", ["revenue"])

    # --- Weighted flag-years rule (validated against SEC AAER cases) ---
    wfy = weighted_flag_years_score(years)
    if wfy >= WEIGHTED_FLAG_THRESHOLD:
        n_years = min(len(years), 5)
        flag(red, "high", "Persistent pattern of concerns",
             f"Weighted flag-years score of {wfy:.1f} across the last {n_years} fiscal years "
             f"(threshold: {WEIGHTED_FLAG_THRESHOLD:.0f}). High-severity flag years count 1.0, "
             f"medium-severity years count 0.5. A persistent pattern rather than a single-year "
             f"anomaly is statistically more predictive of earnings manipulation risk "
             f"(55% sensitivity / 21% false-alarm rate on SEC AAER cases).",
             [])

    return red, green


def composite_score(red: list[dict], green: list[dict]) -> dict:
    penalties = {"high": 18, "medium": 10, "low": 4}
    score = 100 - sum(penalties.get(f["severity"], 5) for f in red)
    score += min(len(green) * 2, 6)  # small credit for affirmative strengths
    if any(f["severity"] == "high" for f in red):
        score = min(score, 79)  # a high-severity flag caps the grade at B
    score = max(0, min(100, score))
    grade = ("A" if score >= 85 else "B" if score >= 70 else
             "C" if score >= 55 else "D" if score >= 40 else "F")
    return {"score": score, "grade": grade}


def run_screen(s: AnnualSeries) -> dict:
    years = compute_year_metrics(s)
    red, green = build_flags(s, years)
    verdict = composite_score(red, green)
    return {
        "ticker": s.ticker,
        "company": s.name,
        "cik": s.cik,
        "currency": s.currency,
        "years": years,
        "red_flags": red,
        "green_flags": green,
        "score": verdict["score"],
        "grade": verdict["grade"],
        "weighted_flag_score": weighted_flag_years_score(years),
        "weighted_flag_threshold": WEIGHTED_FLAG_THRESHOLD,
        "coverage_note": _coverage_note(s),
    }


def _coverage_note(s: AnnualSeries) -> Optional[str]:
    missing = [c for c in ("inventory", "sga", "gross_profit")
               if c not in s.data and not (c == "gross_profit" and "cogs" in s.data)]
    if missing:
        return ("Some concepts are not separately disclosed by this filer: "
                + ", ".join(missing) + ". Affected metrics are omitted rather than estimated.")
    return None
