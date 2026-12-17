"""Spotify Web API search for "play <something>" (#186): the words go to
Spotify's search, and the one item found is played by the Spotify app over
MPRIS (`media open "spotify:…"`). Nothing else is read from the account.

The sign-in is the PKCE refresh token that "Cachivache Spotify sign-in"
saved in the keyring (SPOTIFY_REFRESH_TOKEN, loaded by with-keys.sh with
SPOTIFY_CLIENT_ID). A refresh can return a new refresh token, after which
the old one stops working: the new one is kept in memory and saved back to
the keyring through CACHIVACHE_SECRET_HELPER (scripts/linux/secret.py, the
token on stdin). Tokens are never logged; errors name a status only."""

from __future__ import annotations

import asyncio
import os
import re
import subprocess
import time
from dataclasses import dataclass

import httpx

from ..providers._http import client

TOKEN_URL = "https://accounts.spotify.com/api/token"
SEARCH_URL = "https://api.spotify.com/v1/search"
TOKEN_ENV = "SPOTIFY_REFRESH_TOKEN"
CLIENT_ENV = "SPOTIFY_CLIENT_ID"
HELPER_ENV = "CACHIVACHE_SECRET_HELPER"
# A search already answered is not asked again for a while: the second
# "play some jazz" starts as fast as a volume change. In memory only, a few
# entries, the words and the item found and nothing else of the reply;
# failures and empty answers are never kept. Every entry is removed by its
# own timer CACHE_S after it was kept, asked again or not.
CACHE_S = 15 * 60.0
CACHE_MAX = 32
_URI = re.compile(r"^spotify:(?:track|album|playlist|artist):[A-Za-z0-9]{22}$")
# Words that ask for a mood or genre rather than one song or artist: a
# playlist plays then ("house music", "something chill", "jazz").
_PLAYLISTY = re.compile(r"\b(?:music|playlist|mix|songs|tunes|m[uú]sica|canciones|lista)\b", re.I)


class SpotifyError(RuntimeError):
    """For the user: what went wrong, with no token or response text."""


@dataclass(frozen=True)
class Found:
    uri: str
    name: str
    kind: str  # track | artist | playlist | album


class Spotify:
    def __init__(self, client_id: str, refresh_token: str, *, save=None, clock=time.monotonic):
        self.client_id = client_id
        self._refresh = refresh_token
        self._access: str | None = None
        self._expires = 0.0
        self._lock = asyncio.Lock()
        self._save = save if save is not None else _save_to_keyring
        self._clock = clock
        self._found: dict[str, list] = {}  # words -> [kept at, Found, timer]

    @classmethod
    def from_env(cls) -> Spotify | None:
        cid = os.environ.get(CLIENT_ENV, "").strip()
        token = os.environ.get(TOKEN_ENV, "").strip()
        return cls(cid, token) if cid and token else None

    async def token(self) -> str:
        """An access token, refreshed a minute before it expires."""
        async with self._lock:
            if self._access and self._clock() < self._expires - 60:
                return self._access
            try:
                resp = await client(TOKEN_URL).post(
                    TOKEN_URL,
                    data={"grant_type": "refresh_token", "refresh_token": self._refresh, "client_id": self.client_id},
                    timeout=httpx.Timeout(4.0, connect=3.0),
                )
            except httpx.HTTPError as exc:
                raise SpotifyError(f"unreachable ({type(exc).__name__})") from None
            if resp.status_code != 200:
                code = _error_code(resp)
                if code == "invalid_grant":
                    raise SpotifyError("the sign-in has expired, run Cachivache Spotify sign-in again")
                raise SpotifyError(f"sign-in HTTP {resp.status_code}")
            try:
                body = resp.json()
                access = str(body["access_token"])
                expires_in = float(body.get("expires_in", 3600))
            except (ValueError, KeyError, TypeError):
                raise SpotifyError("sign-in gave an unexpected reply") from None
            rotated = body.get("refresh_token")
            if isinstance(rotated, str) and rotated and rotated != self._refresh:
                # The old one stops working: keep the new one now, save it after.
                self._refresh = rotated
                await asyncio.to_thread(self._save, rotated)
            self._access, self._expires = access, self._clock() + expires_in
            return access

    async def find(self, words: str, *, keep: bool = True) -> Found | None:
        """The one item to play for `words`: a playlist for a mood or genre
        ("house music"), otherwise Spotify's best match (an artist, a song
        or a playlist). An answer kept from an earlier accepted request is
        used again. `keep=False` is for a lookup made before the request is
        accepted (tools/ahead.py): always a fresh search that leaves
        nothing behind, so what the accepted request later keeps is never
        an old answer given a new lifetime. The caller checks `kept` first
        and starts no early search when an answer is already there."""
        words = " ".join(words.split())[:100]
        if not words:
            return None
        if not keep:
            return await self._search(words)
        kept = self.kept(words)
        if kept is not None:
            return kept
        found = await self._search(words)
        self.keep(words, found)
        return found

    def kept(self, words: str) -> Found | None:
        """The answer still being kept for `words`, if any. Nothing is sent."""
        held = self._found.get(" ".join(words.split())[:100].casefold())
        if held is not None and self._clock() - held[0] < CACHE_S:
            return held[1]
        return None

    def keep(self, words: str, found: Found | None) -> None:
        """Remember the answer to an accepted request for `CACHE_S`. Each
        entry has its own timer, so the words are gone after that time even
        if nothing is ever asked again; the timer only removes the entry it
        was set for, never a newer answer under the same words. An answer
        still being kept is left as it is: its time is not extended."""
        key = " ".join(words.split())[:100].casefold()
        if not key or found is None:
            return
        held = self._found.get(key)
        if held is not None and self._clock() - held[0] < CACHE_S:
            return  # asking again never moves the first answer's end forward
        self._forget(key, held)
        while len(self._found) >= CACHE_MAX:
            oldest = next(iter(self._found))
            self._forget(oldest, self._found[oldest])
        entry = [self._clock(), found, None]
        try:
            entry[2] = asyncio.get_running_loop().call_later(CACHE_S, self._forget, key, entry)
        except RuntimeError:
            return  # no loop to end it: not kept at all
        self._found[key] = entry

    def _forget(self, key: str, entry) -> None:
        if entry is not None and self._found.get(key) is entry:
            del self._found[key]
            if entry[2] is not None:
                entry[2].cancel()

    async def _search(self, words: str) -> Found | None:
        playlisty = bool(_PLAYLISTY.search(words))
        params = {"q": words, "type": "playlist" if playlisty else "track,artist,playlist", "limit": 3}
        if not playlisty:
            params["best_match"] = "true"
        for attempt in range(2):
            token = await self.token()
            try:
                resp = await client(SEARCH_URL).get(
                    SEARCH_URL,
                    params=params,
                    headers={"Authorization": f"Bearer {token}"},
                    timeout=httpx.Timeout(4.0, connect=3.0),
                )
            except httpx.HTTPError as exc:
                raise SpotifyError(f"unreachable ({type(exc).__name__})") from None
            if resp.status_code == 401 and not attempt:
                self._access = None  # revoked or expired early: one fresh token
                continue
            if resp.status_code != 200:
                raise SpotifyError(f"HTTP {resp.status_code}")
            try:
                body = resp.json()
            except ValueError:
                raise SpotifyError("the reply was not JSON") from None
            if not isinstance(body, dict):
                raise SpotifyError("the reply was not a search result")
            return pick(body, playlisty)
        return None


_shared: list[Spotify | None] = []


def shared() -> Spotify | None:
    """The brain's one Spotify sign-in (from the environment), or None. One
    instance, so a rotated refresh token is used by every later request."""
    if not _shared:
        _shared.append(Spotify.from_env())
    return _shared[0]


def pick(body: dict, playlisty: bool) -> Found | None:
    """The item to play from a search reply (only well-formed URIs)."""

    def ok(item) -> Found | None:
        if not isinstance(item, dict):
            return None
        uri, kind = item.get("uri"), item.get("type")
        if isinstance(uri, str) and _URI.match(uri) and kind in ("track", "artist", "playlist", "album"):
            return Found(uri, str(item.get("name") or "")[:120], kind)
        return None

    if not playlisty:
        for item in (body.get("best_match") or {}).get("items") or []:
            if found := ok(item):
                return found
    for kind in ("playlists",) if playlisty else ("tracks", "artists", "playlists"):
        for item in (body.get(kind) or {}).get("items") or []:  # null items happen (deleted playlists)
            if found := ok(item):
                return found
    return None


def _error_code(resp) -> str:
    try:
        code = resp.json().get("error")
    except (ValueError, AttributeError):
        return ""
    return code if isinstance(code, str) and re.fullmatch(r"[a-z_]{1,40}", code) else ""


def _save_to_keyring(token: str) -> None:
    """Save a rotated refresh token with the keys helper, the token on
    stdin. Without a helper (tests, other systems) it stays in memory only."""
    helper = os.environ.get(HELPER_ENV)
    if not helper or not os.path.isfile(helper):
        return
    py = os.environ.get("CACHIVACHE_SYSTEM_PYTHON", "/usr/bin/python3")
    try:
        subprocess.run(
            [py, "-I", helper, "store", TOKEN_ENV],
            input=token,
            capture_output=True,
            text=True,
            timeout=15,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        pass  # kept in memory; the next brain start reads the older token
