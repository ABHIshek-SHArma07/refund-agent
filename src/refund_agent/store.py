"""Every SQL statement in the project lives here.

Rules:

- steps.py never imports this module; it stays pure.
- runner.py never writes SQL; it calls these functions.
- each function opens its own connection, so a transaction is one function call.
"""

from __future__ import annotations

import json
import os

import psycopg
from dotenv import load_dotenv

load_dotenv()


def connect() -> psycopg.Connection:
    """Open a connection using DATABASE_URL from .env."""
    url = os.environ.get("DATABASE_URL")
    if not url:
        raise RuntimeError("DATABASE_URL is not set; copy .env.example to .env")
    return psycopg.connect(url)


DEMO_TABLES = (
    "provider.refunds",
    "approvals",
    "events",
    "idempotency",
    "checkpoints",
    "steps",
    "runs",
)


def reset_demo() -> None:
    """Delete every row in the demo tables. Dev/demo only; order matters."""
    with connect() as conn, conn.cursor() as cur:
        for table in DEMO_TABLES:
            cur.execute(f"DELETE FROM {table}")


def create_run(case_id: str) -> tuple[int, bool]:
    """Start a run for this case, or find the existing one.

    Returns (run_id, created). `created` is False when the case already had a run,
    which is normal: the same case may be retried, but it must never start twice.

    ON CONFLICT DO NOTHING is why this is safe: the UNIQUE constraint on
    runs.case_id decides, not a SELECT-then-INSERT in Python.
    """
    with connect() as conn, conn.cursor() as cur:
        cur.execute(
            """
            INSERT INTO runs (case_id, status)
            VALUES (%s, 'running')
            ON CONFLICT (case_id) DO NOTHING
            RETURNING id
            """,
            (case_id,),
        )
        row = cur.fetchone()
        if row is not None:
            return row[0], True

        # Case already exists: reuse its run.
        cur.execute("SELECT id FROM runs WHERE case_id = %s", (case_id,))
        existing = cur.fetchone()
        if existing is None:
            raise RuntimeError(f"could not create or find run for {case_id}")
        return existing[0], False


def record_step(
    run_id: int,
    idx: int,
    kind: str,
    input_data: dict,
    output_data: dict,
    state: dict,
) -> None:
    """Write the finished step and the checkpoint at that point, atomically.

    One connection, one transaction, two inserts. If the process dies between
    them, the transaction rolls back and neither row exists: the case resumes
    from the previous checkpoint instead of claiming a step it cannot restore.
    """
    with connect() as conn, conn.cursor() as cur:
        cur.execute(
            """
            INSERT INTO steps (run_id, idx, kind, input, output, status)
            VALUES (%s, %s, %s, %s::jsonb, %s::jsonb, 'done')
            """,
            (run_id, idx, kind, json.dumps(input_data), json.dumps(output_data)),
        )
        cur.execute(
            """
            INSERT INTO checkpoints (run_id, idx, state)
            VALUES (%s, %s, %s::jsonb)
            """,
            (run_id, idx, json.dumps(state)),
        )


def latest_checkpoint(run_id: int) -> tuple[int, dict] | None:
    """Return (idx, state) of the newest checkpoint, or None for a fresh run."""
    with connect() as conn, conn.cursor() as cur:
        cur.execute(
            "SELECT idx, state FROM checkpoints WHERE run_id = %s ORDER BY idx DESC LIMIT 1",
            (run_id,),
        )
        row = cur.fetchone()
        return (row[0], row[1]) if row else None


def finish_run(run_id: int) -> None:
    """Mark the run done, and drop the lease: nobody owns it any more."""
    with connect() as conn, conn.cursor() as cur:
        cur.execute(
            """
            UPDATE runs
            SET status = 'done', lease_owner = NULL, lease_expires_at = NULL, updated_at = now()
            WHERE id = %s
            """,
            (run_id,),
        )
        cur.execute(
            "INSERT INTO events (run_id, type, payload) VALUES (%s, 'run.finished', '{}'::jsonb)",
            (run_id,),
        )


def claim_key(key: str, run_id: int, amount_cents: int) -> bool:
    """Try to own a real-world action before performing it.

    True  -> the key is ours; the caller may perform the side effect.
    False -> someone already claimed it; the caller must NOT perform it again.

    The UNIQUE constraint does the deciding. Two workers calling this at the same
    instant cannot both get True, which an `if not exists: ...` in Python cannot
    promise.
    """
    with connect() as conn, conn.cursor() as cur:
        cur.execute(
            """
            INSERT INTO idempotency (key, run_id, amount_cents, status)
            VALUES (%s, %s, %s, 'claimed')
            ON CONFLICT (key) DO NOTHING
            RETURNING id
            """,
            (key, run_id, amount_cents),
        )
        row = cur.fetchone()
        if row is not None:
            return True

        # Someone else holds the key: count the attempt, do not take it.
        cur.execute(
            "UPDATE idempotency SET attempts = attempts + 1 WHERE key = %s",
            (key,),
        )
        return False


def get_claim(key: str) -> dict | None:
    """Read what is already known about this action, if anything."""
    with connect() as conn, conn.cursor() as cur:
        cur.execute(
            """
            SELECT key, status, provider_refund_id, amount_cents
            FROM idempotency
            WHERE key = %s
            """,
            (key,),
        )
        row = cur.fetchone()
        if row is None:
            return None
        return {
            "key": row[0],
            "status": row[1],
            "provider_refund_id": row[2],
            "amount_cents": row[3],
        }


def complete_claim(key: str, provider_refund_id: str) -> None:
    """Record the provider's answer on an existing claim."""
    with connect() as conn, conn.cursor() as cur:
        cur.execute(
            """
            UPDATE idempotency
            SET status = 'succeeded', provider_refund_id = %s, updated_at = now()
            WHERE key = %s
            """,
            (provider_refund_id, key),
        )


def expired_runs() -> list[tuple[int, str]]:
    """Runs still marked running whose lease has run out.

    A run that died before it ever took a lease has NULL there, so it counts as
    expired too: nobody can be holding it.
    """
    with connect() as conn, conn.cursor() as cur:
        cur.execute(
            """
            SELECT id, case_id
            FROM runs
            WHERE status = 'running'
              AND (lease_expires_at IS NULL OR lease_expires_at < now())
            ORDER BY id
            """
        )
        return [(row[0], row[1]) for row in cur.fetchall()]



def claim_lease(run_id: int, owner: str, seconds: int) -> bool:
    """Take ownership of a run, unless another worker holds a live lease."""
    with connect() as conn, conn.cursor() as cur:
        cur.execute(
            """
            UPDATE runs
            SET lease_owner = %s,
                lease_expires_at = now() + make_interval(secs => %s::int),
                updated_at = now()
            WHERE id = %s
              AND (lease_owner IS NULL
                   OR lease_expires_at IS NULL
                   OR lease_expires_at < now()
                   OR lease_owner = %s)
            RETURNING id
            """,
            (owner, seconds, run_id, owner),
        )
        return cur.fetchone() is not None


def renew_lease(run_id: int, owner: str, seconds: int) -> bool:
    """Push the expiry forward. False means the lease is no longer ours."""
    with connect() as conn, conn.cursor() as cur:
        cur.execute(
            """
            UPDATE runs
            SET lease_expires_at = now() + make_interval(secs => %s::int),
                updated_at = now()
            WHERE id = %s AND lease_owner = %s
            RETURNING id
            """,
            (seconds, run_id, owner),
        )
        return cur.fetchone() is not None


def get_run(run_id: int) -> dict | None:
    """The run row, or None if it does not exist."""
    with connect() as conn, conn.cursor() as cur:
        cur.execute("SELECT id, case_id, status FROM runs WHERE id = %s", (run_id,))
        row = cur.fetchone()
        if row is None:
            return None
        return {"id": row[0], "case_id": row[1], "status": row[2]}


def park_run(run_id: int) -> None:
    """Stop the run and release the lease: a human is needed."""
    with connect() as conn, conn.cursor() as cur:
        cur.execute(
            """
            UPDATE runs
            SET status = 'pending_approval', lease_owner = NULL,
                lease_expires_at = NULL, updated_at = now()
            WHERE id = %s
            """,
            (run_id,),
        )


def create_approval(run_id: int, amount_cents: int, note: str | None = None) -> None:
    """Open a pending approval for this run, unless one already exists."""
    with connect() as conn, conn.cursor() as cur:
        cur.execute(
            """
            INSERT INTO approvals (run_id, amount_cents, status, note)
            VALUES (%s, %s, 'pending', %s)
            ON CONFLICT (run_id) DO NOTHING
            """,
            (run_id, amount_cents, note),
        )


def get_approval(run_id: int) -> dict | None:
    """The approval for this run, if one was opened."""
    with connect() as conn, conn.cursor() as cur:
        cur.execute(
            """
            SELECT id, run_id, amount_cents, status, decided_by
            FROM approvals
            WHERE run_id = %s
            """,
            (run_id,),
        )
        row = cur.fetchone()
        if row is None:
            return None
        return {
            "id": row[0],
            "run_id": row[1],
            "amount_cents": row[2],
            "status": row[3],
            "decided_by": row[4],
        }


def decide_approval(run_id: int, decision: str, decided_by: str) -> bool:
    """Approve or reject a pending approval.

    False means there was nothing pending for this run. Approving re-opens the
    run so the runner can continue; rejecting closes it as failed.
    """
    with connect() as conn, conn.cursor() as cur:
        cur.execute(
            """
            UPDATE approvals
            SET status = %s, decided_by = %s, decided_at = now()
            WHERE run_id = %s AND status = 'pending'
            RETURNING id
            """,
            (decision, decided_by, run_id),
        )
        if cur.fetchone() is None:
            return False

        new_status = "running" if decision == "approved" else "failed"
        cur.execute(
            "UPDATE runs SET status = %s, updated_at = now() WHERE id = %s",
            (new_status, run_id),
        )
        cur.execute(
            "INSERT INTO events (run_id, type, payload) VALUES (%s, %s, %s::jsonb)",
            (run_id, f"approval.{decision}", json.dumps({"decided_by": decided_by})),
        )
        return True


def record_event(run_id: int, event_type: str, payload: dict | None = None) -> None:
    """Append a lifecycle fact. Events are never updated or deleted."""
    with connect() as conn, conn.cursor() as cur:
        cur.execute(
            "INSERT INTO events (run_id, type, payload) VALUES (%s, %s, %s::jsonb)",
            (run_id, event_type, json.dumps(payload or {})),
        )


def pending_approvals() -> list[dict]:
    """Runs waiting for a human, oldest first."""
    with connect() as conn, conn.cursor() as cur:
        cur.execute(
            """
            SELECT a.run_id, r.case_id, a.amount_cents, a.created_at
            FROM approvals a
            JOIN runs r ON r.id = a.run_id
            WHERE a.status = 'pending'
            ORDER BY a.created_at
            """
        )
        return [
            {
                "run_id": row[0],
                "case_id": row[1],
                "amount_cents": row[2],
                "created_at": row[3],
            }
            for row in cur.fetchall()
        ]


def list_runs(limit: int = 100) -> list[dict]:
    """The newest runs, for the demo window."""
    with connect() as conn, conn.cursor() as cur:
        cur.execute(
            """
            SELECT id, case_id, status, updated_at
            FROM runs
            ORDER BY id DESC
            LIMIT %s
            """,
            (limit,),
        )
        return [
            {
                "id": row[0],
                "case_id": row[1],
                "status": row[2],
                "updated_at": row[3],
            }
            for row in cur.fetchall()
        ]


def list_events(run_id: int, limit: int = 30) -> list[dict]:
    """The newest lifecycle events for one run, newest first."""
    with connect() as conn, conn.cursor() as cur:
        cur.execute(
            """
            SELECT type, payload, created_at
            FROM events
            WHERE run_id = %s
            ORDER BY id DESC
            LIMIT %s
            """,
            (run_id, limit),
        )
        return [
            {
                "type": row[0],
                "payload": row[1],
                "created_at": row[2],
            }
            for row in cur.fetchall()
        ]