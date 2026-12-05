"""The seven steps of one refund case.

A step is a plain function: it receives the accumulated state dict and returns
the facts it produced. The runner merges that return value into the state and
passes it to the next step.

Two rules make crash recovery possible later:

1. A step never writes to the database itself. The runner records what happened,
   in the same transaction as the checkpoint.
2. A step never reads the clock or the network directly. Anything non-deterministic
   (an LLM call, a provider call) is passed in or faked, so a replay is exact.
"""


from __future__ import annotations

import hashlib
import json
from datetime import date
from typing import Any, Callable

from . import llm
from .fake_payment import charge


State = dict[str, Any]
StepFn = Callable[[State], State]

# --- Fake providers -------------------------------------------------------
# Stand-ins for the ticket inbox and the order service. Later these move into a
# separate "provider" schema so the agent cannot grade its own homework.

TICKETS: dict[str, dict[str, Any]] = {
    "T1001": {
        "subject": "Broken headphones",
        "body": "The left side stopped working as soon as I opened the box.",
        "order_id": "O5001",
    },
    "T1002": {
        "subject": "Where is my parcel?",
        "body": "Ordered ten days ago, tracking has not moved.",
        "order_id": "O5002",
    },
    "T1003": {
        "subject": "Laptop arrived cracked",
        "body": "The screen is cracked and the case is dented.",
        "order_id": "O5003",
    },
}

ORDERS: dict[str, dict[str, Any]] = {
    "O5001": {
        "order_id": "O5001",
        "amount_cents": 8900,
        "purchase_date": "2026-11-14",
        "status": "delivered",
        "email": "sam@example.com",
    },
    "O5002": {
        "order_id": "O5002",
        "amount_cents": 2500,
        "purchase_date": "2026-11-14",
        "status": "in_transit",
        "email": "alex@example.com",
    },
    "O5003": {
        "order_id": "O5003",
        "amount_cents": 60000,
        "purchase_date": "2026-12-01",
        "status": "delivered",
        "email": "ravi@example.com",
    },
}

# Policy that applied on the purchase date (later: a versioned lookup).
POLICY_WINDOW_DAYS = 30

# Money tiers, in integer cents ($50.00 and $500.00).
AUTO_LIMIT_CENTS = 5_000
HUMAN_LIMIT_CENTS = 50_000


def money(cents: int) -> str:
    """Format integer cents as dollars, without using floats."""
    return f"${cents // 100}.{cents % 100:02d}"


# --- The steps ------------------------------------------------------------


def read_ticket(state: State) -> State:
    """Turn a ticket id into the facts the later steps need.

    Example of a finished step. Returns only the keys it adds to the state.
    """
    ticket = TICKETS[state["ticket_id"]]
    return {
        "order_id": ticket["order_id"],
        "issue": "damaged",
        "confidence": 0.9,
    }


def lookup_order(state: State) -> State:
    """Load the order, including its amount and purchase date.

    Return keys: order_id, amount_cents, purchase_date, status, email
    """
    order = ORDERS[state["order_id"]]
    return {
        "order_id": order["order_id"],
        "amount_cents": order["amount_cents"],
        "purchase_date": order["purchase_date"],
        "status": order["status"],
        "email": order["email"],
    }


def check_policy(state: State) -> State:
    """Decide whether the policy allows a refund for this order.

    Return keys: window_days, within_window (bool), reason
    """
    purchased = date.fromisoformat(state["purchase_date"])
    days_since_purchase = (date.today() - purchased).days
    within_window = days_since_purchase <= POLICY_WINDOW_DAYS

    if within_window:
        reason = f"purchased {days_since_purchase} days ago, inside the {POLICY_WINDOW_DAYS}-day window"
    else:
        reason = f"purchased {days_since_purchase} days ago, outside the {POLICY_WINDOW_DAYS}-day window"

    return {
        "window_days": POLICY_WINDOW_DAYS,
        "within_window": within_window,
        "days_since_purchase": days_since_purchase,
        "reason": reason,
    }


ALLOWED_DECISIONS = {"refund", "deny", "escalate"}

SYSTEM_PROMPT = """You are a refund reviewer for an online store.
Decide from the facts given. Reply with JSON only, in this shape:
{"decision": "refund" | "deny" | "escalate", "reason": "<one sentence>", "confidence": <0.0-1.0>}

Policy:
- damaged item, inside the refund window -> refund
- not damaged, or outside the window -> deny
- facts unclear or contradictory -> escalate

Money limits are enforced by the system, not by you: never decide based on the amount.
Never invent facts. If unsure, escalate."""


def decide_refund(state: State) -> State:
    """The one step that calls a model.

    Return keys: decision ("refund" | "deny" | "escalate"), reason, confidence
    """
    amount = state["amount_cents"]

    # The money tier is code, not the model's opinion.
    if amount > HUMAN_LIMIT_CENTS:
        return {
            "decision": "escalate",
            "reason": f"{money(amount)} is above the {money(HUMAN_LIMIT_CENTS)} automation limit; needs a human",
            "confidence": 1.0,
        }

    if not llm.enabled():
        return _decide_by_rules(state)

    facts = {
        "issue": state["issue"],
        "days_since_purchase": state.get("days_since_purchase"),
        "within_window": state["within_window"],
        "window_days": state["window_days"],
    }

    try:
        answer = llm.ask_json(SYSTEM_PROMPT, "Case: " + json.dumps(facts))
    except llm.LLMError as exc:
        return {
            "decision": "escalate",
            "reason": f"model unavailable ({exc}); needs a human",
            "confidence": 0.0,
        }

    decision = answer.get("decision")
    if decision not in ALLOWED_DECISIONS:
        return {
            "decision": "escalate",
            "reason": f"model returned an invalid decision: {decision!r}",
            "confidence": 0.0,
        }

    try:
        confidence = float(answer.get("confidence", 0.0))
    except (TypeError, ValueError):
        confidence = 0.0
    confidence = min(max(confidence, 0.0), 1.0)

    return {
        "decision": decision,
        "reason": str(answer.get("reason", ""))[:500],
        "confidence": confidence,
    }


def _decide_by_rules(state: State) -> State:
    """The fake used when no model is configured. Same output shape."""
    amount = state["amount_cents"]

    # Too big for automation: a human decides, regardless of the issue.
    if amount > HUMAN_LIMIT_CENTS:
        return {
            "decision": "escalate",
            "reason": f"{money(amount)} is above the {money(HUMAN_LIMIT_CENTS)} automation limit; needs a human",
            "confidence": 1.0,
        }

    # Policy says no: the issue is not one we cover.
    if state["issue"] != "damaged":
        return {
            "decision": "deny",
            "reason": f"issue '{state['issue']}' is not a covered reason for refund",
            "confidence": 0.6,
        }

    # Policy says no: outside the window that applied on the purchase date.
    if not state["within_window"]:
        return {
            "decision": "deny",
            "reason": state.get("reason", "outside the refund window"),
            "confidence": 0.9,
        }

    return {
        "decision": "refund",
        "reason": f"damaged on arrival, within the {state['window_days']}-day window",
        "confidence": 0.9,
    }


def create_refund(state: State) -> State:
    """Ask the payment provider to refund.

    The provider is idempotent on the key, so calling this twice returns the
    same refund instead of issuing a second one.
    """
    result = charge(f"{state['case_id']}:refund", state["amount_cents"])
    return {
        "provider_refund_id": result["refund_id"],
        "refunded_cents": result["amount_cents"],
        "status": result["status"],
    }


def send_email(state: State) -> State:
    """Tell the customer what happened. Faked.

    Return keys: message_id, status
    """
    digest = hashlib.sha1(f"{state['case_id']}:email".encode()).hexdigest()[:12]
    return {
        "message_id": f"msg_{digest}",
        "to": state["email"],
        "template": state["decision"],
        "status": "sent",
    }


def close_case(state: State) -> State:
    """Mark the case finished.

    Return keys: closed (bool)
    """
    return {"closed": True}


STEPS: list[tuple[str, StepFn]] = [
    ("read_ticket", read_ticket),
    ("lookup_order", lookup_order),
    ("check_policy", check_policy),
    ("decide_refund", decide_refund),
    ("create_refund", create_refund),
    ("send_email", send_email),
    ("close_case", close_case),
]
