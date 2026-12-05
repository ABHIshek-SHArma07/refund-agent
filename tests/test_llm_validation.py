"""The model is never trusted: its answer is parsed and validated.

These tests are offline and free. They replace `llm.ask_json` with a fake that
returns whatever we want, so we can prove every branch of `decide_refund`
without a key, a network call, or the database.

The one thing they cannot prove is that a real endpoint answers well; that is
the manual live run.
"""

from __future__ import annotations

import httpx
import pytest

from refund_agent import llm, steps


def make_state(**overrides):
    """The facts `decide_refund` reads, shaped like the runner's state."""
    state = {
        "issue": "damaged",
        "amount_cents": 8900,
        "within_window": True,
        "window_days": 30,
        "days_since_purchase": 21,
    }
    state.update(overrides)
    return state


def use_model(monkeypatch, answer):
    """Pretend a model is configured and make it answer with `answer`."""
    monkeypatch.setattr(steps.llm, "enabled", lambda: True)
    monkeypatch.setattr(steps.llm, "ask_json", lambda system, user: answer)


# --- the on/off switch ----------------------------------------------------


def test_fake_mode_is_off(monkeypatch):
    monkeypatch.setenv("LLM_MODE", "fake")
    monkeypatch.setenv("LLM_API_KEY", "gsk_test")
    assert llm.enabled() is False


def test_live_without_a_key_is_off(monkeypatch):
    monkeypatch.setenv("LLM_MODE", "live")
    monkeypatch.delenv("LLM_API_KEY", raising=False)
    assert llm.enabled() is False


def test_live_with_a_key_is_on(monkeypatch):
    monkeypatch.setenv("LLM_MODE", "live")
    monkeypatch.setenv("LLM_API_KEY", "gsk_test")
    assert llm.enabled() is True


# --- a valid answer is used as-is -----------------------------------------


def test_valid_answer_passes_through(monkeypatch):
    use_model(
        monkeypatch,
        {"decision": "refund", "reason": "damaged on arrival", "confidence": 0.92},
    )

    result = steps.decide_refund(make_state())

    assert result["decision"] == "refund"
    assert result["reason"] == "damaged on arrival"
    assert result["confidence"] == 0.92


# --- anything unexpected becomes "escalate", never a guess ----------------


def test_unknown_decision_escalates(monkeypatch):
    use_model(monkeypatch, {"decision": "maybe", "reason": "not sure", "confidence": 0.5})

    result = steps.decide_refund(make_state())

    assert result["decision"] == "escalate"
    assert result["confidence"] == 0.0
    assert "invalid decision" in result["reason"]


def test_missing_decision_escalates(monkeypatch):
    use_model(monkeypatch, {"reason": "no decision field", "confidence": 0.5})

    result = steps.decide_refund(make_state())

    assert result["decision"] == "escalate"


def test_model_error_escalates(monkeypatch):
    def boom(system, user):
        raise llm.LLMError("429 rate limited")

    monkeypatch.setattr(steps.llm, "enabled", lambda: True)
    monkeypatch.setattr(steps.llm, "ask_json", boom)

    result = steps.decide_refund(make_state())

    assert result["decision"] == "escalate"
    assert result["confidence"] == 0.0
    assert "429" in result["reason"]


# --- confidence is clamped, never trusted ---------------------------------


@pytest.mark.parametrize(
    "raw, expected",
    [
        (1.5, 1.0),
        (-0.3, 0.0),
        ("0.4", 0.4),
        (None, 0.0),
        ("high", 0.0),
        (7, 1.0),
    ],
)
def test_confidence_is_clamped(monkeypatch, raw, expected):
    use_model(monkeypatch, {"decision": "refund", "reason": "ok", "confidence": raw})

    result = steps.decide_refund(make_state())

    assert result["confidence"] == expected


def test_long_reason_is_truncated(monkeypatch):
    use_model(monkeypatch, {"decision": "deny", "reason": "x" * 600, "confidence": 0.5})

    result = steps.decide_refund(make_state())

    assert len(result["reason"]) == 500


# --- the money tier is code, checked before the model ---------------------


def test_large_amount_escalates_without_calling_the_model(monkeypatch):
    def must_not_be_called(system, user):
        raise AssertionError("the model must not decide amounts above the limit")

    monkeypatch.setattr(steps.llm, "enabled", lambda: True)
    monkeypatch.setattr(steps.llm, "ask_json", must_not_be_called)

    result = steps.decide_refund(make_state(amount_cents=60000))

    assert result["decision"] == "escalate"
    assert result["confidence"] == 1.0


# --- fake mode still answers with rules -----------------------------------


def test_fake_mode_refunds_a_covered_case(monkeypatch):
    monkeypatch.setattr(steps.llm, "enabled", lambda: False)

    result = steps.decide_refund(make_state())

    assert result["decision"] == "refund"


def test_fake_mode_denies_an_uncovered_issue(monkeypatch):
    monkeypatch.setattr(steps.llm, "enabled", lambda: False)

    result = steps.decide_refund(make_state(issue="late delivery"))

    assert result["decision"] == "deny"


# --- ask_json turns every failure into one error --------------------------


class FakeResponse:
    def __init__(self, payload):
        self._payload = payload

    def raise_for_status(self):
        return None

    def json(self):
        return self._payload


def test_ask_json_parses_the_model_content(monkeypatch):
    payload = {"choices": [{"message": {"content": '{"decision": "refund"}'}}]}
    monkeypatch.setattr(llm.httpx, "post", lambda *a, **k: FakeResponse(payload))

    assert llm.ask_json("system", "user") == {"decision": "refund"}


def test_ask_json_wraps_a_transport_error(monkeypatch):
    def boom(*args, **kwargs):
        raise httpx.ConnectError("no route to host")

    monkeypatch.setattr(llm.httpx, "post", boom)

    with pytest.raises(llm.LLMError):
        llm.ask_json("system", "user")


def test_ask_json_wraps_unparseable_content(monkeypatch):
    payload = {"choices": [{"message": {"content": "I think a refund is fine"}}]}
    monkeypatch.setattr(llm.httpx, "post", lambda *a, **k: FakeResponse(payload))

    with pytest.raises(llm.LLMError):
        llm.ask_json("system", "user")


def test_ask_json_wraps_a_missing_choice(monkeypatch):
    monkeypatch.setattr(llm.httpx, "post", lambda *a, **k: FakeResponse({}))

    with pytest.raises(llm.LLMError):
        llm.ask_json("system", "user")
