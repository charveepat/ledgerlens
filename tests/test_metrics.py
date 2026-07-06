"""Metrics-engine tests on synthetic filings — no network required.

The fixtures model two archetypes: a clean cash generator and a company whose
earnings run ahead of cash with receivables outpacing revenue.
"""

import pytest

from app.edgar import AnnualSeries, DataPoint
from app.metrics import compute_year_metrics, run_screen


def _series(ticker: str, years: dict[str, dict[str, float]]) -> AnnualSeries:
    """Build an AnnualSeries from {fy_end: {concept: value}}."""
    s = AnnualSeries(cik=999999, ticker=ticker, name=f"{ticker} Test Corp")
    s.fiscal_year_ends = sorted(years.keys())
    for end, concepts in years.items():
        for concept, value in concepts.items():
            s.data.setdefault(concept, {})[end] = DataPoint(
                value=value, tag=concept, accn="0000999999-25-000001",
                form="10-K", filed="2025-02-01", fy_label=f"FY{end[:4]}",
            )
    return s


def _base_year(rev=1000.0, ni=100.0, cfo=120.0, assets=2000.0, ar=100.0):
    return {
        "revenue": rev, "net_income": ni, "cfo": cfo, "assets": assets,
        "receivables": ar, "current_assets": 800.0, "ppe_net": 600.0,
        "gross_profit": rev * 0.4, "dep_amort": 80.0, "sga": rev * 0.15,
        "current_liabilities": 400.0, "long_term_debt": 300.0,
    }


@pytest.fixture
def clean_co():
    """Cash conversion > 1, negative accruals, steady growth."""
    return _series("CLEAN", {
        "2022-12-31": _base_year(rev=1000, ni=100, cfo=130, assets=2000, ar=100),
        "2023-12-31": _base_year(rev=1100, ni=112, cfo=145, assets=2150, ar=108),
        "2024-12-31": _base_year(rev=1210, ni=125, cfo=160, assets=2300, ar=118),
    })


@pytest.fixture
def accrual_co():
    """Earnings far ahead of cash; receivables exploding vs revenue."""
    return _series("ACCR", {
        "2022-12-31": _base_year(rev=1000, ni=100, cfo=95, assets=2000, ar=100),
        "2023-12-31": _base_year(rev=1150, ni=180, cfo=60, assets=2400, ar=190),
        "2024-12-31": _base_year(rev=1300, ni=280, cfo=5, assets=2900, ar=380),
    })


def test_clean_company_metrics(clean_co):
    years = compute_year_metrics(clean_co)
    latest = years[-1]
    assert latest["cash_conversion"] == pytest.approx(160 / 125, rel=1e-6)
    # accruals = NI - CFO = -35; avg assets = (2150+2300)/2
    assert latest["accruals_ratio"] == pytest.approx(-35 / 2225, rel=1e-6)
    assert latest["revenue_growth"] == pytest.approx(0.1, rel=1e-6)


def test_clean_company_grades_a(clean_co):
    rep = run_screen(clean_co)
    assert rep["grade"] == "A"
    assert rep["red_flags"] == []
    titles = {f["title"] for f in rep["green_flags"]}
    assert "Cash-backed earnings" in titles
    assert "Strong cash conversion" in titles


def test_accrual_company_flags(accrual_co):
    rep = run_screen(accrual_co)
    titles = {f["title"] for f in rep["red_flags"]}
    assert "High accruals" in titles           # (280-5)/2650 avg assets = 10.4%
    assert "Weak cash conversion" in titles    # 5/280 = 1.8%
    assert "Receivables outpacing revenue" in titles  # AR +100% vs rev +13%


def test_high_severity_flag_caps_grade_at_b(accrual_co):
    rep = run_screen(accrual_co)
    assert rep["score"] <= 79
    assert rep["grade"] in ("B", "C", "D", "F")


def test_flags_carry_citations(accrual_co):
    rep = run_screen(accrual_co)
    flag = next(f for f in rep["red_flags"] if f["title"] == "High accruals")
    assert flag["citations"], "red flags must cite source filings"
    assert all(c["url"].startswith("https://www.sec.gov/") for c in flag["citations"])


def test_mscore_computed_with_full_inputs(accrual_co):
    years = compute_year_metrics(accrual_co)
    latest = years[-1]
    assert latest["m_score"] is not None
    assert latest["m_score_model"] == "8-variable"


def test_mscore_falls_back_to_five_variable():
    years_data = {
        "2023-12-31": _base_year(rev=1000, ni=100, cfo=110),
        "2024-12-31": _base_year(rev=1100, ni=110, cfo=120),
    }
    for y in years_data.values():
        del y["sga"]  # filer does not disclose SG&A under the standard tag
    s = _series("NOSGA", years_data)
    latest = compute_year_metrics(s)[-1]
    assert latest["m_score"] is not None
    assert latest["m_score_model"] == "5-variable"


def test_missing_concepts_are_omitted_not_estimated():
    years_data = {
        "2023-12-31": {"revenue": 1000.0, "net_income": 100.0, "cfo": 110.0},
        "2024-12-31": {"revenue": 1100.0, "net_income": 110.0, "cfo": 120.0},
    }
    s = _series("SPARSE", years_data)
    latest = compute_year_metrics(s)[-1]
    assert latest["cash_conversion"] is not None
    assert latest["accruals_ratio"] is None  # no assets -> omitted
    assert latest["dso"] is None             # no receivables -> omitted
    assert latest["m_score"] is None
