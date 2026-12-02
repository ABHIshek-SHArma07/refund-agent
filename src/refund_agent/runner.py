"""Execute the steps of one case, and remember what happened.

The loop does three things per step:

1. skip it if a checkpoint says it is already done
2. run it
3. record the step and the new checkpoint, in one transaction

That third point is what makes resume possible: "where am I?" is a query,
not a variable in memory.
"""

from __future__ import annotations

import os

from .steps import STEPS, State
from .store import (
    claim_key,
    complete_claim,
    create_run,
    finish_run,
    get_claim,
    latest_checkpoint,
    record_step,
)

# Steps whose side effect must happen at most once per case. The value is the
# suffix of the idempotency key: case_T1001_O5001 + ":refund".
GUARDED_STEPS: dict[str, str] = {"create_refund": "refund"}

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


def run_local(ticket_id: str, order_id: str) -> State:
    case_id = build_case_id(ticket_id, order_id)
    run_id, created = create_run(case_id)
    origin = "new" if created else "existing"
    print(f"case: {case_id}  run: {run_id} ({origin})")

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

    for idx, (kind, fn) in enumerate(STEPS):
        if idx <= last_done:
            print(f"{idx}  {kind:<14} -> skipped (already recorded)")
            continue

        input_data = dict(state)  # what the step received
        key = f"{case_id}:{GUARDED_STEPS[kind]}" if kind in GUARDED_STEPS else None

        if key is not None and not claim_key(key, run_id, state["amount_cents"]):
            # Someone already claimed this action. Do not perform it again.
            existing = get_claim(key)
            assert existing is not None
            output = {
                "provider_refund_id": existing["provider_refund_id"],
                "refunded_cents": existing["amount_cents"],
                "status": existing["status"],
                "reused_claim": True,
            }
            state.update(output)
            record_step(run_id, idx, kind, input_data, output, state)
            print(f"{idx}  {kind:<14} -> already claimed ({existing['status']}), not repeated")
              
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
