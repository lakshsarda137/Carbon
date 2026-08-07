"""One HTTPS POST to a chat-completions endpoint, over `urllib`.

This exists instead of the `openai` package for a reason that is entirely about
delivery. Both call sites -- `infer.adjudicate` and `glyphs.propose_character` --
send the same request: a system prompt, one user message, a strict JSON schema,
and a token cap. That is a single POST of JSON. The SDK that was doing it drags
`httpx`, `pydantic`, `pydantic_core` and their dependencies into the app bundle
for about 15MB, which is a quarter of what the whole application is allowed to
weigh, to save writing the thirty lines below.

The wire format is OpenAI's `/chat/completions`, which is what every provider
worth pointing `OPENAI_BASE_URL` at also speaks -- so this is not less portable
than the SDK, it is the same protocol without the packaging.

Failure is always `None`. Every caller treats inference as an optional layer
that leaves the region flat when it does not answer (FR-17), so there is nothing
here that should ever raise into the pipeline.
"""

from __future__ import annotations

import json
import urllib.error
import urllib.request

DEFAULT_BASE_URL = "https://api.openai.com/v1"


def chat_json(
    messages: list[dict],
    schema: dict,
    schema_name: str,
    max_tokens: int,
    settings,
) -> dict | None:
    """POST a strict-JSON-schema chat completion. Returns the parsed object.

    `None` on any failure at all -- no key, no network, a refusal, a malformed
    body, a response that is not the JSON it was asked for.
    """
    if not settings.can_infer:
        return None

    base = (settings.base_url or DEFAULT_BASE_URL).rstrip("/")
    body = json.dumps(
        {
            "model": settings.model,
            "messages": messages,
            "response_format": {
                "type": "json_schema",
                "json_schema": {
                    "name": schema_name,
                    "strict": True,
                    "schema": schema,
                },
            },
            "max_completion_tokens": max_tokens,
        }
    ).encode("utf-8")

    request = urllib.request.Request(
        f"{base}/chat/completions",
        data=body,
        headers={
            "Authorization": f"Bearer {settings.api_key}",
            "Content-Type": "application/json",
        },
        method="POST",
    )

    try:
        # No opener, no session, no connection reuse: a capture makes at most
        # `SWITCH_VLM_MAX_CALLS` requests and then the process goes idle.
        with urllib.request.urlopen(request, timeout=settings.timeout) as response:
            payload = json.loads(response.read().decode("utf-8"))
        content = payload["choices"][0]["message"]["content"]
        if not content:
            return None
        parsed = json.loads(content)
    except Exception:
        return None
    return parsed if isinstance(parsed, dict) else None
