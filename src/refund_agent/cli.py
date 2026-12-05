"""Command line entry point.

    uv run refund-agent run T1001 O5001
    uv run refund-agent sweep
    uv run refund-agent pending
    uv run refund-agent approve 3
    uv run refund-agent reject 3

Kept thin on purpose: parse arguments, call the runner, return an exit code.
"""

from __future__ import annotations

import argparse
import sys

from .runner import parse_case_id, run_local
from .steps import list_cases, money
from .store import decide_approval, get_run, pending_approvals
from .sweeper import sweep


def _decide(run_id: int, decision: str) -> int:
    """Record a human decision, then resume the run if it was approved."""
    if not decide_approval(run_id, decision, decided_by="cli"):
        print(f"run {run_id} has no pending approval")
        return 1

    if decision == "rejected":
        print(f"run {run_id} rejected; no refund will be sent")
        return 0

    run = get_run(run_id)
    assert run is not None
    ticket_id, order_id = parse_case_id(run["case_id"])
    print(f"run {run_id} approved; resuming {run['case_id']}")
    run_local(ticket_id, order_id)
    return 0


def main(argv: list[str] | None = None) -> int:
    # Model text can contain characters the Windows console cannot encode
    # (e.g. a non-breaking hyphen). Replace them instead of crashing mid-run.
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(errors="replace")

    parser = argparse.ArgumentParser(prog="refund-agent", description="Durable AI refund agent")
    sub = parser.add_subparsers(dest="command", required=True)

    run_parser = sub.add_parser("run", help="run one case from start to finish")
    run_parser.add_argument("ticket_id", help="e.g. T1001")
    run_parser.add_argument("order_id", help="e.g. O5001")

    sub.add_parser("sweep", help="resume runs whose lease expired")
    sub.add_parser("pending", help="list runs waiting for approval")
    sub.add_parser("cases", help="list the built-in demo cases")

    approve_parser = sub.add_parser("approve", help="approve a run waiting for a human")
    approve_parser.add_argument("run_id", type=int)

    reject_parser = sub.add_parser("reject", help="reject a run waiting for a human")
    reject_parser.add_argument("run_id", type=int)

    args = parser.parse_args(argv)

    if args.command == "run":
        run_local(args.ticket_id, args.order_id)
        return 0

    if args.command == "sweep":
        sweep()
        return 0

    if args.command == "cases":
        for case in list_cases():
            print(
                f"{case['ticket_id']}  {case['order_id']}  "
                f"{money(case['amount_cents']):>8}  {case['issue']}"
            )
        return 0

    if args.command == "pending":
        rows = pending_approvals()
        if not rows:
            print("nothing waiting")
        for row in rows:
            print(f"run {row['run_id']}  {row['case_id']}  {money(row['amount_cents'])}")
        return 0

    if args.command == "approve":
        return _decide(args.run_id, "approved")

    if args.command == "reject":
        return _decide(args.run_id, "rejected")

    return 1
