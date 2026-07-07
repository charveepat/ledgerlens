"""RAG layer: ask free-text questions about a company's latest 10-K.

Pipeline: fetch filing prose (filing_text.py) -> chunk -> embed into a
persistent Chroma collection (real vector DB, on disk, one collection per
filing) -> retrieve top-k chunks for a question -> Claude answers grounded
ONLY in the retrieved excerpts, with every claim traceable to an Item section.

Embeddings use Chroma's bundled all-MiniLM-L6-v2 ONNX model -- runs locally,
no embedding API, no extra cost. Only the answer-synthesis step calls Claude,
and it shares LedgerLens's existing spend ledger and budget cap.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path

import chromadb

from .filing_text import Filing10K, fetch_latest_10k
from . import narrative

CHROMA_DIR = Path(__file__).resolve().parent.parent / ".cache" / "chroma"
CHUNK_WORDS = 180
CHUNK_OVERLAP_WORDS = 30
TOP_K = 5

MODEL = narrative.MODEL


@dataclass
class Chunk:
    text: str
    item: str
    title: str
    chunk_index: int


def _chunk_section(item: str, title: str, text: str) -> list[Chunk]:
    words = text.split()
    chunks = []
    start = 0
    idx = 0
    step = CHUNK_WORDS - CHUNK_OVERLAP_WORDS
    while start < len(words):
        piece = " ".join(words[start:start + CHUNK_WORDS])
        if piece:
            chunks.append(Chunk(text=piece, item=item, title=title, chunk_index=idx))
        idx += 1
        start += step
    return chunks


def chunk_filing(filing: Filing10K) -> list[Chunk]:
    out: list[Chunk] = []
    for section in filing.sections:
        out.extend(_chunk_section(section.item, section.title, section.text))
    return out


def _collection_name(filing: Filing10K) -> str:
    return f"f_{filing.ticker.lower()}_{filing.accession.replace('-', '')}"


def _get_client() -> chromadb.PersistentClient:
    CHROMA_DIR.mkdir(parents=True, exist_ok=True)
    return chromadb.PersistentClient(path=str(CHROMA_DIR))


def get_or_build_collection(ticker: str):
    """Returns (collection, filing). Builds + embeds once per (ticker, accession);
    later calls for the same filing reuse the persisted collection."""
    filing = fetch_latest_10k(ticker)
    client = _get_client()
    name = _collection_name(filing)
    existing = {c.name for c in client.list_collections()}
    collection = client.get_or_create_collection(name)
    if name not in existing:
        chunks = chunk_filing(filing)
        collection.add(
            ids=[f"{c.item}-{c.chunk_index}" for c in chunks],
            documents=[c.text for c in chunks],
            metadatas=[{"item": c.item, "title": c.title, "chunk_index": c.chunk_index}
                       for c in chunks],
        )
    return collection, filing


SYSTEM_PROMPT = """You are a research assistant answering a question about a
company's 10-K filing using ONLY the excerpts provided. Rules:
- Answer strictly from the excerpts. Do not use outside knowledge about the
  company, its financials, or recent events.
- Every claim must reference which Item section it came from, e.g. "(Item 1A —
  Risk Factors)".
- If the excerpts don't address the question, say so plainly instead of
  guessing.
- 100-200 words, analyst tone, no investment recommendation."""


def ask(ticker: str, question: str, k: int = TOP_K) -> dict:
    """Returns {answer, citations, model, tokens_in, tokens_out, usd, total_usd,
    budget_usd} or raises RuntimeError if over budget / missing key."""
    narrative.check_budget()
    api_key = narrative.api_key()
    if not api_key:
        raise RuntimeError(
            "No API key found. Paste your key into ledgerlens/.env as "
            "ANTHROPIC_API_KEY=sk-ant-..."
        )

    collection, filing = get_or_build_collection(ticker)
    result = collection.query(query_texts=[question], n_results=k)
    docs = result["documents"][0]
    metas = result["metadatas"][0]

    if not docs:
        raise RuntimeError("No indexed filing text to search — try re-running the screen.")

    context_blocks = []
    citations = []
    for doc, meta in zip(docs, metas):
        label = f"Item {meta['item']} — {meta['title']}"
        context_blocks.append(f"[{label}]\n{doc}")
        citations.append({"item": meta["item"], "title": meta["title"]})

    context = "\n\n---\n\n".join(context_blocks)
    user_content = (
        f"Filing: {filing.ticker} {filing.form} filed {filing.filed}\n\n"
        f"Excerpts:\n\n{context}\n\n---\n\nQuestion: {question}"
    )

    import anthropic
    client = anthropic.Anthropic(api_key=api_key)
    msg = client.messages.create(
        model=MODEL,
        max_tokens=400,
        system=SYSTEM_PROMPT,
        messages=[{"role": "user", "content": user_content}],
    )
    tokens_in = msg.usage.input_tokens
    tokens_out = msg.usage.output_tokens
    usd = (tokens_in / 1e6 * narrative.PRICE_IN_PER_MTOK
           + tokens_out / 1e6 * narrative.PRICE_OUT_PER_MTOK)
    ledger = narrative.record_spend(filing.ticker, tokens_in, tokens_out, usd, kind="rag_qa")

    return {
        "answer": msg.content[0].text,
        "citations": citations,
        "filing": {"form": filing.form, "filed": filing.filed, "url": filing.doc_url},
        "model": MODEL,
        "tokens_in": tokens_in,
        "tokens_out": tokens_out,
        "usd": round(usd, 5),
        "total_usd": ledger["total_usd"],
        "budget_usd": narrative.SPEND_LIMIT_USD,
    }
