"""LedgerLens API — earnings-quality screens from free SEC EDGAR data."""

from __future__ import annotations

from pathlib import Path

from fastapi import Body, FastAPI, HTTPException, Query
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from .edgar import EdgarError, fetch_annual_series
from .metrics import run_screen
from . import narrative
from . import rag

app = FastAPI(title="LedgerLens", version="0.2.0")
STATIC = Path(__file__).resolve().parent / "static"


@app.get("/api/screen/{ticker}")
def screen(ticker: str, ai: bool = Query(False, description="Generate AI narrative (uses API credits)")):
    try:
        series = fetch_annual_series(ticker)
    except EdgarError as e:
        raise HTTPException(status_code=404, detail=str(e))
    report = run_screen(series)
    if ai:
        try:
            report["narrative"] = narrative.claude_narrative(report)
        except Exception as e:
            report["narrative"] = {"text": narrative.template_narrative(report),
                                   "source": "template", "error": str(e)}
    else:
        report["narrative"] = {"text": narrative.template_narrative(report), "source": "template"}
    return report


@app.post("/api/ask/{ticker}")
def ask(ticker: str, payload: dict = Body(...)):
    question = (payload.get("question") or "").strip()
    if not question:
        raise HTTPException(status_code=400, detail="Missing 'question' in request body.")
    try:
        return rag.ask(ticker, question)
    except EdgarError as e:
        raise HTTPException(status_code=404, detail=str(e))
    except RuntimeError as e:
        raise HTTPException(status_code=402, detail=str(e))


@app.get("/api/spend")
def spend():
    ledger = narrative.read_ledger()
    return {"total_usd": ledger["total_usd"], "budget_usd": narrative.SPEND_LIMIT_USD,
            "calls": ledger["calls"][-20:]}


@app.get("/")
def index():
    return FileResponse(STATIC / "index.html")


app.mount("/static", StaticFiles(directory=STATIC), name="static")
