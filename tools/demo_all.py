"""Run every built-in case once, then print a status summary.

    uv run --no-sync python tools/demo_all.py             # add to the board
    uv run --no-sync python tools/demo_all.py --reset     # clean board first
    uv run --no-sync python tools/demo_all.py --dry-run   # list, touch nothing

Approvals are left for a human on purpose. Run `refund-agent pending`, or open
tools/demo_gui.py, to approve or reject them.

Set LLM_MODE=fake for a fast, free, offline run; leave it live to see the model.
"""

from __future__ import annotations

import sys

from refund_agent import fake_payment, store
from refund_agent.console import safe_streams
from refund_agent.runner import run_local
from refund_agent.steps import list_cases, money


def main() -> None:
    safe_streams()
    cases = list_cases()

    if "--dry-run" in sys.argv:
        for case in cases:
            print(
                f"{case['ticket_id']}  {case['order_id']}  "
                f"{money(case['amount_cents']):>8}  {case['issue']}"
            )
        return

    if "--reset" in sys.argv:
        store.reset_demo()
        print("database reset\n")

    for case in cases:
        print(
            f"\n=== {case['ticket_id']} {case['order_id']}  "
            f"{money(case['amount_cents'])}  {case['issue']} ==="
        )
        try:
            run_local(case["ticket_id"], case["order_id"])
        except Exception as exc:  # keep going: one bad case must not stop the demo
            print(f"  error: {exc}")

    runs = {run["case_id"]: run for run in store.list_runs(limit=500)}
    print("\n--- summary ---")
    for case in cases:
        case_id = f"case_{case['ticket_id']}_{case['order_id']}"
        run = runs.get(case_id)
        status = run["status"] if run else "not started"
        print(
            f"{case['ticket_id']}  {money(case['amount_cents']):>8}  "
            f"{case['issue']:<12}  {status}"
        )

    print(
        f"\npending approvals: {len(store.pending_approvals())}  |  "
        f"refunds at the provider: {fake_payment.count_refunds()}"
    )


if __name__ == "__main__":
    main()
