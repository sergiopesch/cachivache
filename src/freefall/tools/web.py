"""Brave Search API: web results for a query, no browser involved.

The key comes from the environment (BRAVE_SEARCH_API_KEY or BRAVE_API_KEY,
see config.DEFAULT_KEY_ENVS) and is never logged. Only the query text is
sent, never the transcript around it or the screen."""

from __future__ import annotations

import html
import re
from dataclasses import dataclass

import httpx

from ..providers._http import client

BRAVE_URL = "https://api.search.brave.com/res/v1/web/search"
_TAGS = re.compile(r"<[^>]+>")
MISSING_KEY = "no Brave Search key (save BRAVE_SEARCH_API_KEY with the Cachivache keys window)"


class SearchError(RuntimeError):
    pass


class SearchKeyError(SearchError):
    """A missing key or a refusal of access warrants checking the key before retrying."""


@dataclass(frozen=True)
class Result:
    title: str
    url: str
    snippet: str


def _clean(text: str) -> str:
    return " ".join(html.unescape(_TAGS.sub("", text or "")).split())


def parse(body: dict, limit: int = 5) -> list[Result]:
    """Web results plus any extra snippets Brave attaches to them."""
    out: list[Result] = []
    for item in (body.get("web") or {}).get("results") or []:
        url = item.get("url") or ""
        if not url.startswith("https://") and not url.startswith("http://"):
            continue
        snippet = _clean(item.get("description", ""))
        extra = [_clean(s) for s in item.get("extra_snippets") or [] if isinstance(s, str)]
        if extra:
            snippet = " ".join([snippet, *extra[:2]]).strip()
        out.append(Result(_clean(item.get("title", "")), url, snippet[:600]))
        if len(out) >= limit:
            break
    return out


def _key_error(resp: httpx.Response) -> bool:
    if resp.status_code != 422:
        return resp.status_code in (401, 403)
    # Brave also uses 422 for query validation. Only the exact error.code
    # identifies an invalid subscription token. Never forward the payload.
    try:
        body = resp.json()
    except (ValueError, RecursionError):
        return False
    error = body.get("error") if isinstance(body, dict) else None
    return isinstance(error, dict) and error.get("code") == "SUBSCRIPTION_TOKEN_INVALID"


async def search(
    query: str, key: str, *, count: int = 5, timeout: float = 4.0, country: str | None = None
) -> list[Result]:
    query = query.strip()[:400]
    if not query:
        raise SearchError("empty search")
    try:
        resp = await client(BRAVE_URL).get(
            BRAVE_URL,
            params={
                "q": query,
                "count": count,
                "extra_snippets": "true",
                "text_decorations": "false",
                **({"country": country} if country else {}),
            },
            headers={"Accept": "application/json", "X-Subscription-Token": key},
            timeout=httpx.Timeout(timeout, connect=min(timeout, 3.0)),
        )
    except httpx.HTTPError as exc:
        raise SearchError(f"Brave Search unreachable: {type(exc).__name__}") from None
    if resp.status_code != 200:
        # Never echo the body: it can quote the request headers.
        error = SearchKeyError if _key_error(resp) else SearchError
        raise error(f"Brave Search: HTTP {resp.status_code}")
    try:
        return parse(resp.json(), count)
    except ValueError:
        raise SearchError("Brave Search: not JSON") from None
