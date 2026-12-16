"""Cards the brain builds for the stage window (ADR 0004, protocol/stage.v1.json).

Plain data only; the stage renders text with textContent. Sizes are capped
here so a long answer or web snippet can never exceed the stage line limit.
"""

from __future__ import annotations

import uuid

TITLE_MAX = 200
TEXT_MAX = 1200
SNIPPET_MAX = 300
SOURCES_MAX = 5


def card_id() -> str:
    return "c_" + uuid.uuid4().hex[:24]


def _cut(text: str, n: int) -> str:
    text = " ".join((text or "").split())
    return text if len(text) <= n else text[: n - 1].rstrip() + "…"


def answer_card(request: str, outcome, cid: str | None = None) -> dict:
    """The answer tier's result (tools.answer.Outcome) as one card: an answer
    with its sources, or web results when the answer is a search summary."""
    sources = [
        {"title": _cut(r.title, TITLE_MAX), "url": r.url[:2000], "snippet": _cut(r.snippet, SNIPPET_MAX)}
        for r in (outcome.sources or [])[:SOURCES_MAX]
        if r.url.startswith(("https://", "http://"))
    ]
    text = _cut(outcome.text, TEXT_MAX)
    if outcome.kind == "search" and sources:
        data = {"query": _cut(outcome.query or request, TITLE_MAX), "text": text, "items": sources}
        kind = "results"
    else:
        data = {"text": text, "sources": [{"title": s["title"], "url": s["url"]} for s in sources]}
        kind = "answer"
    return {
        "id": cid or card_id(),
        "kind": kind,
        "state": "ready",
        "title": _cut(request, TITLE_MAX),
        "data": data,
        "actions": [],
        "private": False,
    }
