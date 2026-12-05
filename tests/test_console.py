"""Console safety: a model's odd character must never kill a run."""

from __future__ import annotations

import io
import sys

from refund_agent.console import safe_streams


def test_unencodable_characters_are_replaced(monkeypatch):
    """A cp1252 console must print a non-breaking hyphen instead of raising."""
    buffer = io.BytesIO()
    stream = io.TextIOWrapper(buffer, encoding="cp1252", errors="strict")
    monkeypatch.setattr(sys, "stdout", stream)
    monkeypatch.setattr(sys, "stderr", stream)

    safe_streams()
    print("non\u2011breaking hyphen \u2192 done")  # would raise without the fix
    stream.flush()

    assert b"non?breaking hyphen ? done" in buffer.getvalue()


def test_safe_streams_is_idempotent():
    """Entry points may call it more than once (CLI, then a tool)."""
    safe_streams()
    safe_streams()
