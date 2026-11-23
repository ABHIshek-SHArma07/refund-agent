"""Reference model for refund-agent (teaching aid, not the acceptance test).

This in-memory model encodes the intended crash behavior so we can discuss
and verify the logic without a database or API key.

The real acceptance test is tests/test_crash_matrix.py, which runs the agent
as a real subprocess, crashes it at named points, resumes it, and counts
refunds and emails on the fake provider's side (per the PDF explainer).

Run: uv run --with pytest pytest -q tests/test_reference_model.py
"""

import pytest

STEPS = [
    "read_ticket",
    "lookup_order",
    "check_policy",
    "decide",
    "create_refund",
    "send_email",
    "close_case",
]

AUTO_CAP = 50
HUMAN_CAP = 500


class Crashed(Exception):
    """Simulated process death at a chosen point."""


class ReferenceAgent:
    """Small reference model of the required behavior."""

    def __init__(self, amount: int, crash_after: int | None = None,
                 crash_after_effect: bool = False, approved: bool = False):
        self.amount = amount
        self.crash_after = crash_after
        self.crash_after_effect = crash_after_effect
        self.approved = approved
        self.completed: set[int] = set()
        self.keys: set[str] = set()
        self.payments: list[int] = []
        self.emails: list[str] = []
        self.status = "running"

    # --- idempotent side effects -------------------------------------------------
    def claim(self, key: str) -> bool:
        """Return True if this effect must be performed, False if already done."""
        if key in self.keys:
            return False
        self.keys.add(key)          # record intent BEFORE the effect
        return True

    def do_refund(self) -> None:
        key = "order_58213:refund"
        if self.claim(key):
            self.payments.append(self.amount)

    def do_email(self) -> None:
        key = "order_58213:send_email"
        if self.claim(key):
            self.emails.append("refund approved")

    # --- runner ------------------------------------------------------------------
    def run(self) -> None:
        for idx, step in enumerate(STEPS, start=1):
            if idx in self.completed:
                continue                       # resume: skip finished work

            if step == "decide" and self.amount > AUTO_CAP and not self.approved:
                self.status = "pending_approval"
                return                         # human gate, not a failure

            if step == "create_refund":
                self.do_refund()
                if self.crash_after_effect and idx == self.crash_after:
                    raise Crashed(f"crash after effect at step {idx}")
            elif step == "send_email":
                self.do_email()
                if self.crash_after_effect and idx == self.crash_after:
                    raise Crashed(f"crash after effect at step {idx}")

            if idx == self.crash_after and not self.crash_after_effect:
                raise Crashed(f"crash at step {idx}")

            self.completed.add(idx)            # checkpoint AFTER success

        self.status = "done"


# --- 1. happy path ---------------------------------------------------------------
def test_happy_path_produces_exactly_one_refund_and_one_email():
    agent = ReferenceAgent(amount=20)
    agent.run()
    assert agent.status == "done"
    assert agent.payments == [20]
    assert agent.emails == ["refund approved"]


# --- 2. the crash matrix: every crash point converges ----------------------------
@pytest.mark.parametrize("crash_at", list(range(1, 8)))
def test_crash_before_mark_then_resume(crash_at):
    first = ReferenceAgent(amount=20, crash_after=crash_at)
    with pytest.raises(Crashed):
        first.run()

    # new process, same persisted state (completed steps + idempotency keys)
    resumed = ReferenceAgent(amount=20)
    resumed.completed = set(first.completed)
    resumed.keys = set(first.keys)
    resumed.payments = list(first.payments)
    resumed.emails = list(first.emails)
    resumed.run()

    assert resumed.status == "done"
    assert len(resumed.payments) == 1, "double refund"
    assert len(resumed.emails) == 1, "duplicate email"


@pytest.mark.parametrize("effect_step", [5, 6])
def test_crash_after_side_effect_before_checkout(effect_step):
    """The dangerous window: effect happened, checkpoint did not."""
    first = ReferenceAgent(amount=20, crash_after=effect_step, crash_after_effect=True)
    with pytest.raises(Crashed):
        first.run()

    resumed = ReferenceAgent(amount=20)
    resumed.completed = set(first.completed)
    resumed.keys = set(first.keys)          # intent was persisted before effect
    resumed.payments = list(first.payments)
    resumed.emails = list(first.emails)
    resumed.run()

    assert resumed.status == "done"
    assert len(resumed.payments) == 1
    assert len(resumed.emails) == 1


# --- 3. approval tiers -----------------------------------------------------------
def test_small_refund_auto_executes():
    agent = ReferenceAgent(amount=20)
    agent.run()
    assert agent.status == "done"
    assert agent.payments == [20]


def test_medium_refund_waits_for_human_then_executes_once():
    agent = ReferenceAgent(amount=89)
    agent.run()
    assert agent.status == "pending_approval"
    assert agent.payments == []

    agent.approved = True
    agent.run()
    assert agent.status == "done"
    assert agent.payments == [89]
    assert len(agent.payments) == 1


def test_large_refund_never_auto_executes():
    agent = ReferenceAgent(amount=900)
    agent.run()
    assert agent.status == "pending_approval"
    assert agent.payments == []


# --- 4. no silent loss -----------------------------------------------------------
def test_stuck_run_is_recoverable_by_sweeper():
    """A run left running forever is found and resumed - never silently lost."""
    agent = ReferenceAgent(amount=20, crash_after=2)
    with pytest.raises(Crashed):
        agent.run()
    assert agent.status == "running"          # observable, not silent

    resumed = ReferenceAgent(amount=20)
    resumed.completed = set(agent.completed)
    resumed.keys = set(agent.keys)
    resumed.run()
    assert resumed.status == "done"
