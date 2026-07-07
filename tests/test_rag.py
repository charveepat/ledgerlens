"""RAG chunking and section-splitting tests — synthetic filing text, no network.

Retrieval quality (embeddings, Chroma) and the Claude call in rag.ask() need a
real filing and an API key, so they're exercised manually against live EDGAR
(see README) rather than in this offline suite.
"""

from app.filing_text import _split_sections
from app.rag import Chunk, _chunk_section, chunk_filing
from app.filing_text import Filing10K, FilingSection


def _toc_and_body(item: str, title: str, body_words: int) -> str:
    """Build fake filing text with a table-of-contents entry (short gap to the
    next header) followed by the real section body (long gap)."""
    body = " ".join(f"word{i}" for i in range(body_words))
    return f"Item {item}. {title}\n" + body


def test_split_sections_skips_table_of_contents():
    toc = "Item 1. Business 1\nItem 1A. Risk Factors 5\nItem 7. MD&A 20\n"
    body_1 = "Item 1.    Business\n" + " ".join(f"biz{i}" for i in range(500))
    body_1a = "Item 1A.    Risk Factors\n" + " ".join(f"risk{i}" for i in range(500))
    text = toc + body_1 + "\n" + body_1a
    sections = _split_sections(text)
    items = {s.item: s for s in sections}
    assert "1" in items and "1A" in items
    assert "biz0" in items["1"].text
    assert "risk0" in items["1A"].text
    # The short TOC lines must not have been picked up as section bodies.
    assert "biz0" not in items["1A"].text


def test_split_sections_only_keeps_sections_of_interest():
    text = ("Item 1.    Business\n" + " ".join(f"biz{i}" for i in range(500)) + "\n"
            + "Item 8.    Financial Statements\n" + " ".join(f"fin{i}" for i in range(500)))
    sections = _split_sections(text)
    items = {s.item for s in sections}
    assert "1" in items
    assert "8" not in items  # excluded by design -- tables, not prose


def test_chunk_section_overlaps_and_covers_all_words():
    text = " ".join(f"w{i}" for i in range(400))
    chunks = _chunk_section("1A", "Risk Factors", text)
    assert len(chunks) > 1
    assert all(c.item == "1A" and c.title == "Risk Factors" for c in chunks)
    # Consecutive chunks share the overlap window.
    first_words = chunks[0].text.split()
    second_words = chunks[1].text.split()
    assert first_words[-1] != second_words[0]  # sanity: not identical single word
    overlap = set(first_words[-30:]) & set(second_words[:30])
    assert overlap  # some words carry over between adjacent chunks
    # The last word in the section shows up in the final chunk.
    assert "w399" in chunks[-1].text


def test_chunk_filing_flattens_all_sections():
    filing = Filing10K(
        cik=1, ticker="TEST", accession="0000000000-25-000001", filed="2025-01-01",
        form="10-K", doc_url="https://example.com",
        sections=[
            FilingSection(item="1", title="Business", text=" ".join(f"a{i}" for i in range(50))),
            FilingSection(item="1A", title="Risk Factors", text=" ".join(f"b{i}" for i in range(50))),
        ],
    )
    chunks = chunk_filing(filing)
    assert {c.item for c in chunks} == {"1", "1A"}
    assert isinstance(chunks[0], Chunk)
