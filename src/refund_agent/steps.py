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
from datetime import date, timedelta
from typing import Any, Callable

from . import llm
from .fake_payment import charge


State = dict[str, Any]
StepFn = Callable[[State], State]

# --- Fake providers -------------------------------------------------------
# Stand-ins for the ticket inbox and the order service. Later these move into a
# separate "provider" schema so the agent cannot grade its own homework.

def _days_ago(days: int) -> str:
    """A purchase date relative to today, so the demo window never goes stale."""
    return (date.today() - timedelta(days=days)).isoformat()


def _days_since(purchase_date: str) -> int:
    """How old an order is today, in whole days."""
    return (date.today() - date.fromisoformat(purchase_date)).days


TICKETS: dict[str, dict[str, Any]] = {
    "T1001": {
        "subject": "Broken headphones",
        "body": "The left side stopped working as soon as I opened the box.",
        "order_id": "O5001",
        "issue": "damaged",
    },
    "T1002": {
        "subject": "Cracked screen",
        "body": "The screen arrived cracked and the box was dented.",
        "order_id": "O5002",
        "issue": "damaged",
    },
    "T1003": {
        "subject": "Laptop arrived cracked",
        "body": "The screen is cracked and the case is dented.",
        "order_id": "O5003",
        "issue": "damaged",
    },
    # Not covered: the parcel is late, nothing is damaged.
    "T1004": {
        "subject": "Where is my parcel?",
        "body": "Tracking has not moved in ten days.",
        "order_id": "O5004",
        "issue": "shipping",
    },
    # Damaged, but bought too long ago to be covered.
    "T1005": {
        "subject": "Mug handle broke",
        "body": "The handle snapped after a week.",
        "order_id": "O5005",
        "issue": "damaged",
    },
    # Clean mid-size case: refund, then the $50 gate asks a human.
    "T1006": {
        "subject": "Lamp arrived shattered",
        "body": "The glass base was in pieces when I opened it.",
        "order_id": "O5006",
        "issue": "damaged",
    },
    # Boundary cases: exactly at, and one cent over, each money tier.
    "T1007": {
        "subject": "Phone case cracked",
        "body": "The corner is cracked and the phone no longer fits.",
        "order_id": "O5007",
        "issue": "damaged",
    },
    "T1008": {
        "subject": "Charger melted",
        "body": "The plug melted on first use.",
        "order_id": "O5008",
        "issue": "damaged",
    },
    "T1009": {
        "subject": "Monitor has dead pixels",
        "body": "A band of pixels is black.",
        "order_id": "O5009",
        "issue": "damaged",
    },
    "T1010": {
        "subject": "TV arrived broken",
        "body": "The panel is shattered.",
        "order_id": "O5010",
        "issue": "damaged",
    },
    # Not covered: a preference, not a defect.
    "T1011": {
        "subject": "Changed my mind",
        "body": "I no longer want this item.",
        "order_id": "O5011",
        "issue": "changed_mind",
    },
    # Damaged, but one day past the 30-day window.
    "T1012": {
        "subject": "Speaker stopped working",
        "body": "It went silent after a month.",
        "order_id": "O5012",
        "issue": "damaged",
    },
}

ORDERS: dict[str, dict[str, Any]] = {
    "O5001": {
        "order_id": "O5001",
        "amount_cents": 8900,
        "purchase_date": _days_ago(21),
        "status": "delivered",
        "email": "sam@example.com",
    },
    "O5002": {
        "order_id": "O5002",
        "amount_cents": 2500,
        "purchase_date": _days_ago(21),
        "status": "delivered",
        "email": "alex@example.com",
    },
    "O5003": {
        "order_id": "O5003",
        "amount_cents": 60000,
        "purchase_date": _days_ago(4),
        "status": "delivered",
        "email": "ravi@example.com",
    },
    "O5004": {
        "order_id": "O5004",
        "amount_cents": 4000,
        "purchase_date": _days_ago(10),
        "status": "in_transit",
        "email": "nina@example.com",
    },
    "O5005": {
        "order_id": "O5005",
        "amount_cents": 3000,
        "purchase_date": _days_ago(45),
        "status": "delivered",
        "email": "omar@example.com",
    },
    "O5006": {
        "order_id": "O5006",
        "amount_cents": 12000,
        "purchase_date": _days_ago(5),
        "status": "delivered",
        "email": "priya@example.com",
    },
    "O5007": {
        "order_id": "O5007",
        "amount_cents": 5000,
        "purchase_date": _days_ago(3),
        "status": "delivered",
        "email": "lena@example.com",
    },
    "O5008": {
        "order_id": "O5008",
        "amount_cents": 5001,
        "purchase_date": _days_ago(3),
        "status": "delivered",
        "email": "marco@example.com",
    },
    "O5009": {
        "order_id": "O5009",
        "amount_cents": 50000,
        "purchase_date": _days_ago(3),
        "status": "delivered",
        "email": "sara@example.com",
    },
    "O5010": {
        "order_id": "O5010",
        "amount_cents": 50001,
        "purchase_date": _days_ago(3),
        "status": "delivered",
        "email": "tom@example.com",
    },
    "O5011": {
        "order_id": "O5011",
        "amount_cents": 7500,
        "purchase_date": _days_ago(5),
        "status": "delivered",
        "email": "uma@example.com",
    },
    "O5012": {
        "order_id": "O5012",
        "amount_cents": 6000,
        "purchase_date": _days_ago(31),
        "status": "delivered",
        "email": "victor@example.com",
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


def list_cases() -> list[dict]:
    """The built-in demo cases, for `refund-agent cases` and the demo window."""
    cases = []
    for ticket_id, ticket in TICKETS.items():
        order = ORDERS[ticket["order_id"]]
        cases.append(
            {
                "ticket_id": ticket_id,
                "order_id": ticket["order_id"],
                "subject": ticket["subject"],
                "body": ticket["body"],
                "issue": ticket["issue"],
                "amount_cents": order["amount_cents"],
                "days_since_purchase": _days_since(order["purchase_date"]),
            }
        )
    return cases


def expected_outcome(case: dict) -> str:
    """The policy's expectation for a listed case, for the demo UIs."""
    if case["amount_cents"] > HUMAN_LIMIT_CENTS:
        return "escalate -> parks"
    if case["issue"] != "damaged":
        return "deny (not covered)"
    if case["days_since_purchase"] > POLICY_WINDOW_DAYS:
        return "deny (outside window)"
    if case["amount_cents"] > AUTO_LIMIT_CENTS:
        return "refund -> parks"
    return "refund -> auto"


# --- The steps ------------------------------------------------------------


def read_ticket(state: State) -> State:
    """Turn a ticket id into the facts the later steps need.

    Example of a finished step. Returns only the keys it adds to the state.
    """
    ticket = TICKETS[state["ticket_id"]]
    return {
        "order_id": ticket["order_id"],
        "issue": ticket["issue"],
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
    days_since_purchase = _days_since(state["purchase_date"])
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
