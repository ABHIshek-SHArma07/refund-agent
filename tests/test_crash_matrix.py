"""Kill the agent at every crash point, recover, and count refunds.

Each test:

1. cleans the database
2. runs the CLI with CRASH_AT=<point>  -> the process dies, exit code 1
3. expires the dead worker's lease     -> what 30 seconds would do
4. runs the sweeper                    -> takes the run over
5. asserts the provider issued exactly one refund
"""

from __future__ import annotations

import os
import subprocess
import sys

import psycopg
import pytest
from dotenv import load_dotenv

load_dotenv()

TICKET = "T1002"  # 2500 cents: below the $50 auto-approval limit
ORDER = "O5002"

STEP_KINDS = [
    "read_ticket",
    "lookup_order",
    "check_policy",
    "decide_refund",
    "create_refund",
    "send_email",
    "close_case",
]
CRASH_POINTS = [f"{when}_{kind}" for kind in STEP_KINDS for when in ("before", "after")]

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _conn() -> psycopg.Connection:
    return psycopg.connect(os.environ["DATABASE_URL"], autocommit=True)


def _reset() -> None:
    with _conn() as conn, conn.cursor() as cur:
        cur.execute(
            """
            DELETE FROM provider.refunds;
            DELETE FROM approvals;
            DELETE FROM idempotency;
            DELETE FROM checkpoints;
            DELETE FROM steps;
            DELETE FROM runs;
            """
        )


def _cli(*args: str, crash_at: str | None = None) -> subprocess.CompletedProcess:
    env = os.environ.copy()
    env.pop("CRASH_AT", None)
    if crash_at is not None:
        env["CRASH_AT"] = crash_at
    return subprocess.run(
        [sys.executable, "-m", "refund_agent", *args],
        cwd=PROJECT_ROOT,
        env=env,
        capture_output=True,
        text=True,
    )


def _expire_leases() -> None:
    """Pretend the 30 seconds passed: this is what the clock would do."""
    with _conn() as conn, conn.cursor() as cur:
        cur.execute("UPDATE runs SET lease_expires_at = now() - interval '1 second'")


def _facts() -> tuple[int, int, str]:
    with _conn() as conn, conn.cursor() as cur:
        cur.execute("SELECT count(*) FROM provider.refunds")
        refunds = cur.fetchone()[0]
        cur.execute("SELECT count(*) FROM idempotency")
        claims = cur.fetchone()[0]
        cur.execute("SELECT status FROM runs")
        status = cur.fetchone()[0]
    return refunds, claims, status


def _run_id() -> int:
    with _conn() as conn, conn.cursor() as cur:
        cur.execute("SELECT id FROM runs")
        return cur.fetchone()[0]


@pytest.mark.parametrize("crash_at", CRASH_POINTS)
def test_crash_then_sweep_refunds_once(crash_at: str) -> None:
    _reset()

    crashed = _cli("run", TICKET, ORDER, crash_at=crash_at)
    assert crashed.returncode == 1, crashed.stderr
    assert "CRASH at" in crashed.stdout

    _expire_leases()
    swept = _cli("sweep")
    assert swept.returncode == 0, swept.stderr

    refunds, claims, status = _facts()
    assert refunds == 1, f"{crash_at}: provider issued {refunds} refunds"
    assert claims == 1, f"{crash_at}: {claims} claims"
    assert status == "done", f"{crash_at}: run ended as {status}"


def test_second_run_changes_nothing() -> None:
    _reset()

    assert _cli("run", TICKET, ORDER).returncode == 0
    assert _cli("run", TICKET, ORDER).returncode == 0

    refunds, claims, status = _facts()
    assert (refunds, claims, status) == (1, 1, "done")


def test_large_refund_waits_for_a_human() -> None:
    _reset()

    result = _cli("run", "T1001", "O5001")  # 8900 cents
    assert result.returncode == 0, result.stderr
    assert "needs a human" in result.stdout

    refunds, _, status = _facts()
    assert refunds == 0
    assert status == "pending_approval"

    run_id = _run_id()
    approved = _cli("approve", str(run_id))
    assert approved.returncode == 0, approved.stderr

    refunds, claims, status = _facts()
    assert (refunds, claims, status) == (1, 1, "done")


def test_escalation_waits_and_a_human_can_approve() -> None:
    _reset()

    result = _cli("run", "T1003", "O5003")  # 60000 cents: above the automation limit
    assert result.returncode == 0, result.stderr
    assert "needs a human (escalate)" in result.stdout

    refunds, _, status = _facts()
    assert refunds == 0
    assert status == "pending_approval"

    run_id = _run_id()
    assert _cli("approve", str(run_id)).returncode == 0

    refunds, claims, status = _facts()
    assert (refunds, claims, status) == (1, 1, "done")
