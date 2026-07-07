"""Analyst-narrative layer.

Two modes:
  * template — deterministic summary built from computed metrics; always free.
  * claude   — Claude API writes the narrative, grounded ONLY in the metrics
               JSON we pass it. Never called unless explicitly requested.

Budget guardrails (Charvee's account): every call is logged to a local spend
ledger with token counts and dollar cost; calls are refused once the ledger
reaches SPEND_LIMIT_USD, which sits below her $4 account cap for safety.
"""

from __future__ import annotations

import json
import os
import time
from pathlib import Path

MODEL = "claude-haiku-4-5"
PRICE_IN_PER_MTOK = 1.00   # USD per million input tokens
PRICE_OUT_PER_MTOK = 5.00  # USD per million output tokens
SPEND_LIMIT_USD = 3.80     # hard stop below the $4 account cap

LEDGER = Path(__file__).resolve().parent.parent / ".cache" / "llm_spend.json"
ENV_FILE = Path(__file__).resolve().parent.parent / ".env"


def _api_key() -> str | None:
    """ANTHROPIC_API_KEY from the environment, else from the local .env file."""
    if os.environ.get("ANTHROPIC_API_KEY"):
        return os.environ["ANTHROPIC_API_KEY"]
    if ENV_FILE.exists():
        for line in ENV_FILE.read_text().splitlines():
            line = line.strip()
            if line.startswith("ANTHROPIC_API_KEY=") and not line.startswith("#"):
                return line.split("=", 1)[1].strip().strip('"').strip("'") or None
    return None


def read_ledger() -> dict:
    if LEDGER.exists():
        return json.loads(LEDGER.read_text())
    return {"total_usd": 0.0, "calls": []}


def _record(ticker: str, tokens_in: int, tokens_out: int, usd: float, kind: str = "narrative") -> dict:
    ledger = read_ledger()
    ledger["calls"].append({
        "ts": time.strftime("%Y-%m-%d %H:%M:%S"),
        "ticker": ticker,
        "kind": kind,
        "model": MODEL,
        "tokens_in": tokens_in,
        "tokens_out": tokens_out,
        "usd": round(usd, 6),
    })
    ledger["total_usd"] = round(ledger["total_usd"] + usd, 6)
    LEDGER.parent.mkdir(exist_ok=True)
    LEDGER.write_text(json.dumps(ledger, indent=2))
    return ledger


def record_spend(ticker: str, tokens_in: int, tokens_out: int, usd: float, kind: str = "narrative") -> dict:
    """Public wrapper so other modules (e.g. rag.py) share one spend ledger."""
    return _record(ticker, tokens_in, tokens_out, usd, kind=kind)


def api_key() -> str | None:
    return _api_key()


def check_budget() -> None:
    """Raise if the shared spend ledger has hit its cap. Call before any LLM call."""
    ledger = read_ledger()
    if ledger["total_usd"] >= SPEND_LIMIT_USD:
        raise RuntimeError(
            f"LLM spend limit reached (${ledger['total_usd']:.2f} of "
            f"${SPEND_LIMIT_USD:.2f} budget). Generation disabled."
        )


def template_narrative(report: dict) -> str:
    y = report["years"][-1]
    parts = [
        f"{report['company']} screens at {report['grade']} "
        f"({report['score']}/100) on earnings quality for {y['label']}."
    ]
    if y.get("cash_conversion") is not None:
        parts.append(f"Operating cash flow ran at {y['cash_conversion']:.0%} of net income.")
    if y.get("accruals_ratio") is not None:
        parts.append(f"The accruals ratio was {y['accruals_ratio']:.1%} of average assets.")
    if y.get("m_score") is not None:
        parts.append(f"Beneish M-Score: {y['m_score']:.2f} (threshold −1.78).")
    if report["red_flags"]:
        parts.append("Watch items: " + "; ".join(f["title"].lower() for f in report["red_flags"]) + ".")
    else:
        parts.append("No red flags triggered on the current screen.")
    return " ".join(parts)


SYSTEM_PROMPT = """You are a senior equity research analyst writing the summary
paragraph of an earnings-quality screen. You will receive computed metrics as
JSON. Rules:
- Use ONLY the numbers provided. Never estimate, extrapolate, or add outside
  knowledge about the company. If a metric is null, do not mention it.
- 120-180 words, one or two paragraphs, professional buy-side tone.
- Reference fiscal years by their labels. State the composite grade.
- Interpret, don't recite: explain what the pattern of numbers implies about
  earnings quality, and what a careful reader should verify in the filings.
- No investment recommendation, no price targets."""


def claude_narrative(report: dict) -> dict:
    """Returns {text, source, tokens_in, tokens_out, usd, total_usd} or raises."""
    ledger = read_ledger()
    if ledger["total_usd"] >= SPEND_LIMIT_USD:
        raise RuntimeError(
            f"LLM spend limit reached (${ledger['total_usd']:.2f} of "
            f"${SPEND_LIMIT_USD:.2f} budget). Narrative generation disabled."
        )
    api_key = _api_key()
    if not api_key:
        raise RuntimeError(
            "No API key found. Paste your key into ledgerlens/.env as "
            "ANTHROPIC_API_KEY=sk-ant-..."
        )

    import anthropic
    client = anthropic.Anthropic(api_key=api_key)

    # Strip citations to keep the prompt lean; the model narrates metrics only.
    slim = {k: v for k, v in report.items() if k not in ("red_flags", "green_flags")}
    slim["red_flags"] = [{"severity": f["severity"], "title": f["title"], "detail": f["detail"]}
                         for f in report["red_flags"]]
    slim["green_flags"] = [{"title": f["title"], "detail": f["detail"]}
                           for f in report["green_flags"]]

    msg = client.messages.create(
        model=MODEL,
        max_tokens=400,
        system=SYSTEM_PROMPT,
        messages=[{"role": "user", "content": json.dumps(slim, default=str)}],
    )
    tokens_in = msg.usage.input_tokens
    tokens_out = msg.usage.output_tokens
    usd = tokens_in / 1e6 * PRICE_IN_PER_MTOK + tokens_out / 1e6 * PRICE_OUT_PER_MTOK
    ledger = _record(report["ticker"], tokens_in, tokens_out, usd)

    return {
        "text": msg.content[0].text,
        "source": "claude",
        "model": MODEL,
        "tokens_in": tokens_in,
        "tokens_out": tokens_out,
        "usd": round(usd, 5),
        "total_usd": ledger["total_usd"],
        "budget_usd": SPEND_LIMIT_USD,
    }
