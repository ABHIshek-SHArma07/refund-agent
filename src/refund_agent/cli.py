"""Command line entry point.

    uv run refund-agent run T1001 O5001

Kept thin on purpose: parse arguments, call the runner, return an exit code.
"""

from __future__ import annotations

import argparse

from .runner import run_local


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="refund-agent", description="Durable AI refund agent")
    sub = parser.add_subparsers(dest="command", required=True)

    run_parser = sub.add_parser("run", help="run one case from start to finish")
    run_parser.add_argument("ticket_id", help="e.g. T1001")
    run_parser.add_argument("order_id", help="e.g. O5001")

    args = parser.parse_args(argv)

    if args.command == "run":
        run_local(args.ticket_id, args.order_id)
        return 0

    return 1
