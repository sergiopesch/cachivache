"""Stream text commands from the OpenAI Responses SSE endpoint."""

import base64
import json
import os
from dataclasses import asdict


from ._http import client as pooled_client
from .base import Frame, Message, ProviderError, StreamTiming


def image_part(frame: Frame):
    data = base64.b64encode(frame.jpeg).decode("ascii")
    return {"type": "input_image", "image_url": "data:image/jpeg;base64," + data}


def inputs(messages, images):
    items = [{"role": m.role, "content": m.content} for m in messages]
    if images:
        if not items or items[-1]["role"] != "user":
            items.append({"role": "user", "content": ""})
        text = items[-1]["content"]
        parts = [{"type": "input_text", "text": text}] if text else []
        items[-1]["content"] = parts + [image_part(f) for f in images]
    return items


# The lowest reasoning effort each model accepts (model pages, 16 Dec 2026).
# Left out, GPT-6 Luna reasons at "medium": seconds of thinking, counted
# against max_output_tokens, before a one-line route or a two-sentence
# answer. Only listed models get the field: others answer HTTP 400 to an
# effort they do not have (GPT-6 Astra and the 6.2 models reject "none").
QUICK_EFFORT = {"gpt-6-luna": "none"}


class OpenAIResponses:
    supports_images = True
    supports_audio_in = False

    def __init__(self, model="gpt-6-luna", *, api_key=None, base_url="https://api.openai.com/v1"):
        self.model = model
        self.name = f"openai:{model}"
        self.api_key = api_key
        self.base_url = base_url.rstrip("/")
        # For callers that want speed over deliberation (the answer path's
        # router and summary); None when this model has no known low effort.
        self.quick_effort = QUICK_EFFORT.get(model)

    async def stream(self, messages: list[Message], *, images=(), tools=(), max_tokens=800, effort=None):
        self.timing = StreamTiming()
        body = {
            "model": self.model,
            "input": inputs(messages, images),
            "stream": True,
            "store": False,
            "max_output_tokens": max_tokens,
        }
        if effort:
            body["reasoning"] = {"effort": effort}
        if tools:
            body["tools"] = [{"type": "function", **asdict(t)} for t in tools]
        key = self.api_key or os.environ.get("OPENAI_API_KEY")
        if not key:
            raise ProviderError("no OpenAI API key (set OPENAI_API_KEY)")
        # Pooled per base URL (_http.client): the router, answer and planner
        # calls reuse one warm TLS connection instead of a handshake each.
        client = pooled_client(self.base_url)
        async with client.stream(
            "POST",
            f"{self.base_url}/responses",
            headers={"Authorization": f"Bearer {key}"},
            json=body,
            timeout=60,
        ) as response:
            self.timing.mark_headers()
            if not response.is_success:
                raise ProviderError(f"OpenAI Responses: HTTP {response.status_code}")
            async for line in response.aiter_lines():
                if not line.startswith("data:"):
                    continue
                data = line[5:].strip()
                if data == "[DONE]":
                    self.timing.mark_done()
                    return
                event = json.loads(data)
                kind = event["type"]
                if kind == "response.output_text.delta":
                    self.timing.mark_token()
                    yield event["delta"]
                elif kind == "response.completed":
                    self.timing.mark_done()
                    usage = event["response"].get("usage") or {}
                    self.timing.input_tokens = usage.get("input_tokens")
                    self.timing.output_tokens = usage.get("output_tokens")
                    return
                elif kind in (
                    "error",
                    "response.failed",
                    "response.incomplete",
                    "response.refusal.done",
                ):
                    raise ProviderError(f"OpenAI Responses: {kind}", code=_why(kind, event))
            raise ProviderError("Responses stream ended prematurely")


def _why(kind: str, event: dict) -> str:
    """The fixed identifiers that say why a stream stopped, e.g.
    "response.incomplete.max_output_tokens"; never the message text."""
    response = event.get("response") if isinstance(event.get("response"), dict) else {}
    details = response.get("incomplete_details") or {}
    error = response.get("error") or event
    reason = details.get("reason") if isinstance(details, dict) else None
    if not reason and isinstance(error, dict):
        reason = error.get("code") or (error.get("type") if error is not event else None)
    return f"{kind}.{reason}" if isinstance(reason, str) and reason else kind


def create(model, config):
    return OpenAIResponses(
        model,
        api_key=config.api_key("openai"),
        base_url=config.base_url("openai") or "https://api.openai.com/v1",
    )
