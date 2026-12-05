"""The built-in demo cases stay honest: each one hits a known branch.

These run the fake decision path only — no database, no network, no key.
"""

from __future__ import annotations

import pytest

from refund_agent import steps


def decide(ticket_id: str, monkeypatch) -> str:
    monkeypatch.setattr(steps.llm, "enabled", lambda: False)
    state = {"ticket_id": ticket_id}
    state.update(steps.read_ticket(state))
    state.update(steps.lookup_order(state))
    state.update(steps.check_policy(state))
    return steps.decide_refund(state)["decision"]


@pytest.mark.parametrize(
    "ticket_id, expected",
    [
        ("T1001", "refund"),    # damaged, in window, $89 -> refund then human gate
        ("T1002", "refund"),    # damaged, in window, $25 -> auto
        ("T1003", "escalate"),  # $600 -> above the automation ceiling
        ("T1004", "deny"),      # shipping, not a covered reason
        ("T1005", "deny"),      # damaged but 45 days old
        ("T1006", "refund"),    # damaged, in window, $120 -> refund then human gate
        ("T1007", "refund"),    # exactly $50.00 -> auto
        ("T1008", "refund"),    # $50.01 -> refund then human gate
        ("T1009", "refund"),    # exactly $500.00 -> refund then human gate
        ("T1010", "escalate"),  # $500.01 -> above the ceiling
        ("T1011", "deny"),      # changed mind, not a covered reason
        ("T1012", "deny"),      # damaged but 31 days old
    ],
)
def test_each_case_hits_its_branch(monkeypatch, ticket_id, expected):
    assert decide(ticket_id, monkeypatch) == expected


def test_read_ticket_uses_the_ticket_issue():
    assert steps.read_ticket({"ticket_id": "T1004"})["issue"] == "shipping"


def test_list_cases_covers_every_ticket():
    assert {case["ticket_id"] for case in steps.list_cases()} == set(steps.TICKETS)
