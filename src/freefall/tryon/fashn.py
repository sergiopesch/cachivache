"""FASHN try-on (https://docs.fashn.ai, read 17 Dec 2026).

``POST /v1/run`` starts a prediction and returns its id; ``GET
/v1/status/{id}`` is polled until it is ``completed`` or ``failed``. The
pictures travel as data URIs both ways (``return_base64``), so nothing is
fetched from a second host and FASHN keeps the result for an hour at most
instead of three days.

Two models: ``tryon-max`` (current; about 10 s in ``fast`` at 1k) and
``tryon-v1.6`` (legacy; about 5 s in ``performance``). One credit per
picture in the modes used here. The key is FASHN_API_KEY from the keys
window; it is sent only to api.fashn.ai and never logged.
"""

from __future__ import annotations

import asyncio
import time

import httpx

from ..providers._http import client
from .base import CATEGORIES, TryOnError, data_uri, from_data_uri

URL = "https://api.fashn.ai"
MODELS = ("tryon-max", "tryon-v1.6")
POLL_S = 0.4  # status allows 50 requests per 10 s
DEADLINE_S = 60.0
RUN_TIMEOUT = httpx.Timeout(connect=5.0, read=30.0, write=30.0, pool=5.0)
POLL_TIMEOUT = httpx.Timeout(connect=5.0, read=10.0, write=5.0, pool=5.0)
WAITING = {"starting", "in_queue", "processing"}


def body(model: str, person: bytes, garment: bytes, category: str = "auto", mode: str | None = None) -> dict:
    if model not in MODELS:
        raise TryOnError(f"try-on: unknown FASHN model {model!r}")
    if category not in CATEGORIES:
        raise TryOnError(f"try-on: unknown category {category!r}")
    if model == "tryon-max":
        inputs = {
            "model_image": data_uri(person),
            "product_image": data_uri(garment),
            "generation_mode": mode or "fast",
            "resolution": "1k",
            "output_format": "png",
            "return_base64": True,
        }
    else:
        inputs = {
            "model_image": data_uri(person),
            "garment_image": data_uri(garment),
            "category": category,
            "mode": mode or "performance",
            "garment_photo_type": "auto",
            "output_format": "png",
            "return_base64": True,
        }
    return {"model_name": model, "inputs": inputs}


def _error(payload: object) -> str:
    err = payload.get("error") if isinstance(payload, dict) else None
    if isinstance(err, dict):
        name = str(err.get("name") or "error")[:40]
        # Only the error's name: its message can quote what was sent.
        return name if name.isidentifier() else "error"
    return "error" if err else ""


class Fashn:
    name = "fashn"

    def __init__(self, key: str, model: str = "tryon-max", mode: str | None = None, sleep=asyncio.sleep):
        if not key:
            raise TryOnError("try-on: no FASHN key (save FASHN_API_KEY with the Cachivache keys window)")
        self._key = key
        self.model = model
        self.mode = mode
        self._sleep = sleep
        self.ms: dict[str, float] = {}

    async def _call(self, method: str, path: str, timeout: httpx.Timeout, json=None) -> dict:
        try:
            resp = await client(URL).request(
                method,
                URL + path,
                json=json,
                headers={"authorization": f"Bearer {self._key}"},
                timeout=timeout,
            )
        except httpx.HTTPError as exc:
            raise TryOnError(f"try-on: FASHN unreachable ({type(exc).__name__})") from None
        try:
            payload = resp.json()
        except ValueError:
            payload = None
        if resp.status_code != 200 or not isinstance(payload, dict):
            why = _error(payload)
            # Never the body: it can quote headers or the pictures.
            raise TryOnError(f"try-on: FASHN HTTP {resp.status_code}" + (f" {why}" if why else ""))
        return payload

    async def wear(self, person: bytes, garment: bytes, category: str = "auto") -> bytes:
        t0 = time.monotonic()
        started = await self._call(
            "POST", "/v1/run", RUN_TIMEOUT, body(self.model, person, garment, category, self.mode)
        )
        run_id = started.get("id")
        if _error(started) or not isinstance(run_id, str) or not run_id.replace("-", "").isalnum():
            raise TryOnError(f"try-on: FASHN refused the request ({_error(started) or 'no id'})")
        self.ms = {"run": (time.monotonic() - t0) * 1000}
        polls = 0
        while True:
            if time.monotonic() - t0 > DEADLINE_S:
                raise TryOnError(f"try-on: FASHN gave no picture in {DEADLINE_S:.0f} s")
            await self._sleep(POLL_S)
            polls += 1
            state = await self._call("GET", f"/v1/status/{run_id}", POLL_TIMEOUT)
            status = state.get("status")
            if status in WAITING:
                continue
            if status != "completed":
                raise TryOnError(f"try-on: FASHN failed ({_error(state) or 'failed'})")
            out = state.get("output")
            if not isinstance(out, list) or not out:
                raise TryOnError("try-on: FASHN answered without a picture")
            self.ms.update(total=(time.monotonic() - t0) * 1000, polls=polls)
            return from_data_uri(out[0])
