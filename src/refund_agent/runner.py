"""Execute the steps of one case, and remember what happened.

The loop does three things per step:

1. skip it if a checkpoint says it is already done
2. run it
3. record the step and the new checkpoint, in one transaction

That third point is what makes resume possible: "where am I?" is a query,
not a variable in memory.

Before any step runs, the runner takes a lease on the run and renews it every
step. The lease is how another process tells "still working" from "died".
"""

from __future__ import annotations

import os

from .fake_payment import get as get_refund
from .steps import AUTO_LIMIT_CENTS, STEPS, State, money
from .store import (
    claim_key,
    claim_lease,
    complete_claim,
    create_approval,
    create_run,
    finish_run,
    get_approval,
    get_claim,
    get_run,
    latest_checkpoint,
    park_run,
    record_event,
    record_step,
    renew_lease,
)

# Steps whose side effect must happen at most once per case. The value is the
# suffix of the idempotency key: case_T1001_O5001 + ":refund".
GUARDED_STEPS: dict[str, str] = {"create_refund": "refund"}

# How long a worker may hold a run before another one may take it.
LEASE_SECONDS = 30


def _crash_point(name: str) -> None:
    """Die instantly if CRASH_AT names this point. Like pulling the plug."""
    if os.environ.get("CRASH_AT") == name:
        print(f"--- CRASH at {name} ---", flush=True)
        os._exit(1)


def build_case_id(ticket_id: str, order_id: str) -> str:
    """The case is the pair (ticket, order). Not the run.

    Same ticket about the same order => same case => the same idempotency keys.
    """
    return f"case_{ticket_id}_{order_id}"


def parse_case_id(case_id: str) -> tuple[str, str]:
    """case_T1001_O5001 -> ("T1001", "O5001"). Undoes build_case_id.

    The sweeper only has a case id, but run_local needs the two parts.
    """
    _, ticket_id, order_id = case_id.split("_", 2)
    return ticket_id, order_id


def run_local(ticket_id: str, order_id: str) -> State:
    case_id = build_case_id(ticket_id, order_id)
    run_id, created = create_run(case_id)
    origin = "new" if created else "existing"
    print(f"case: {case_id}  run: {run_id} ({origin})")

    run = get_run(run_id)
    if run is not None and run["status"] in ("done", "failed"):
        print(f"run {run_id} is already {run['status']}; nothing to do")
        return {}

    if created:
        record_event(run_id, "run.started", {"case_id": case_id})

    owner = f"pid-{os.getpid()}"
    if not claim_lease(run_id, owner, LEASE_SECONDS):
        print(f"run {run_id} is owned by another worker; not touching it")
        return {}

    checkpoint = latest_checkpoint(run_id)
    if checkpoint is None:
        last_done = -1
        state: State = {
            "ticket_id": ticket_id,
            "order_id": order_id,
            "case_id": case_id,
            "run_id": run_id,
        }
    else:
        last_done, state = checkpoint
        print(f"resuming after step {last_done}")
        record_event(run_id, "run.resumed", {"after_step": last_done})

    for idx, (kind, fn) in enumerate(STEPS):
        if not renew_lease(run_id, owner, LEASE_SECONDS):
            raise RuntimeError(f"lost the lease on run {run_id}")

        if idx <= last_done:
            print(f"{idx}  {kind:<14} -> skipped (already recorded)")
            continue

        input_data = dict(state)  # what the step received
        key = f"{case_id}:{GUARDED_STEPS[kind]}" if kind in GUARDED_STEPS else None

        # --- human gate: decide before any money moves -------------------
        if kind == "create_refund":
            decision = state.get("decision")
            approval = get_approval(run_id)

            if decision == "deny":
                output = {"skipped": True, "reason": "decision was deny"}
                state.update(output)
                record_step(run_id, idx, kind, input_data, output, state)
                print(f"{idx}  {kind:<14} -> skipped (decision was deny)")
                continue

            # An approved escalation becomes a refund: the human outranks the model.
            approved = approval is not None and approval["status"] == "approved"
            if approved:
                state["decision"] = decision = "refund"

            needs_human = not approved and (
                decision == "escalate"
                or (decision == "refund" and state["amount_cents"] > AUTO_LIMIT_CENTS)
            )
            if needs_human:
                if approval is None:
                    note = (
                        "escalated by the model"
                        if decision == "escalate"
                        else "above the auto limit"
                    )
                    create_approval(run_id, state["amount_cents"], note)
                park_run(run_id)
                record_event(
                    run_id,
                    "approval.requested",
                    {"amount_cents": state["amount_cents"], "decision": decision},
                )
                print(
                    f"{idx}  {kind:<14} -> {money(state['amount_cents'])} needs a human "
                    f"({decision}); run: refund-agent approve {run_id}"
                )
                return state

       
        if key is not None and not claim_key(key, run_id, state["amount_cents"]):
            existing = get_claim(key)
            assert existing is not None

            if existing["status"] == "succeeded":
                output = {
                    "provider_refund_id": existing["provider_refund_id"],
                    "refunded_cents": existing["amount_cents"],
                    "status": existing["status"],
                    "reused_claim": True,
                }
            else:
                # Claimed but never confirmed: someone died mid-way.
                # Only the provider knows whether the money actually moved.
                done = get_refund(key)
                if done is None:
                    output = fn(state)                      # it never happened: charge now
                    complete_claim(key, output["provider_refund_id"])
                else:
                    output = {
                        "provider_refund_id": done["refund_id"],
                        "refunded_cents": done["amount_cents"],
                        "status": done["status"],
                        "reused_claim": True,
                    }
                    complete_claim(key, done["refund_id"])

            state.update(output)
            record_step(run_id, idx, kind, input_data, output, state)
            print(f"{idx}  {kind:<14} -> resolved ({output['status']}), not repeated")
            continue
        _crash_point(f"before_{kind}")

        output = fn(state)
        state.update(output)

        if key is not None:
            complete_claim(key, output["provider_refund_id"])

        record_step(run_id, idx, kind, input_data, output, state)
        _crash_point(f"after_{kind}")
        print(f"{idx}  {kind:<14} -> {output}")

    finish_run(run_id)
    print("done")
    return state