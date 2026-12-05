"""One call to a chat model, and nothing else.

Configured from .env:
    LLM_MODE=fake|live
    LLM_BASE_URL=https://api.groq.com/openai/v1   (any OpenAI-compatible endpoint)
    LLM_MODEL=openai/gpt-oss-20b
    LLM_API_KEY=gsk_...

The answer is never trusted: the caller parses and validates it.
"""

from __future__ import annotations

import json
import os

import httpx
from dotenv import dotenv_values, find_dotenv

DEFAULT_BASE_URL = "https://api.groq.com/openai/v1"
DEFAULT_MODEL = "openai/gpt-oss-20b"
TIMEOUT_SECONDS = 20


def _pin_model_config() -> None:
    """Let .env define the model, even if the host exported LLM_* itself.

    dotenv.load_dotenv() does not override variables that already exist in the
    environment. An editor or agent host can export LLM_BASE_URL/LLM_MODEL for
    its own use; without this, the agent would send the .env key to that
    endpoint and fail with 401. Only LLM_* is pinned, so CRASH_AT and
    DATABASE_URL keep their normal environment precedence.
    """
    path = find_dotenv()
    if not path:
        return
    for key, value in dotenv_values(path).items():
        if key.startswith("LLM_") and value is not None:
            os.environ[key] = value


_pin_model_config()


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