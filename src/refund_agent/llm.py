"""One call to a chat model, and nothing else.

Configured from .env:
    LLM_MODE=fake|live
    LLM_BASE_URL=https://api.groq.com/openai/v1   (any OpenAI-compatible endpoint)
    LLM_MODEL=llama-3.1-8b-instant
    LLM_API_KEY=gsk_...

The answer is never trusted: the caller parses and validates it.
"""

from __future__ import annotations

import json
import os

import httpx

DEFAULT_BASE_URL = "https://api.groq.com/openai/v1"
DEFAULT_MODEL = "llama-3.1-8b-instant"
TIMEOUT_SECONDS = 20


class LLMError(RuntimeError):
    """The model could not be asked, or did not answer with usable JSON."""


def enabled() -> bool:
    """True only when a real model is configured."""
    mode = os.environ.get("LLM_MODE", "fake")
    return mode != "fake" and bool(os.environ.get("LLM_API_KEY"))


def ask_json(system: str, user: str) -> dict:
    """Ask the model and return the parsed JSON object.

    Raises LLMError on any transport problem or unusable answer; the caller
    decides what to do (in this project: escalate).
    """
    base = os.environ.get("LLM_BASE_URL", DEFAULT_BASE_URL).rstrip("/")
    payload = {
        "model": os.environ.get("LLM_MODEL", DEFAULT_MODEL),
        "temperature": 0,
        "response_format": {"type": "json_object"},
        "messages": [
            {"role": "system", "content": system},
            {"role": "user", "content": user},
        ],
    }

    try:
        response = httpx.post(
            f"{base}/chat/completions",
            headers={"Authorization": f"Bearer {os.environ['LLM_API_KEY']}"},
            json=payload,
            timeout=TIMEOUT_SECONDS,
        )
        response.raise_for_status()
        content = response.json()["choices"][0]["message"]["content"]
        return json.loads(content)
    except (httpx.HTTPError, KeyError, IndexError, TypeError, ValueError) as exc:
        raise LLMError(str(exc)) from exc