"""Clear every table the demo touches, in dependency order. Dev/demo only.

Run from the project folder:

    uv run --no-sync python tools/reset_db.py

It uses DATABASE_URL from .env, so there is no psql path or password to type.
"""

from __future__ import annotations

from refund_agent import store

TABLES = [
    "provider.refunds",
    "approvals",
    "events",
    "idempotency",
    "checkpoints",
    "steps",
    "runs",
]


def main() -> None:
    with store.connect() as conn, conn.cursor() as cur:
        for table in TABLES:
            cur.execute(f"DELETE FROM {table}")
    print("cleared:", ", ".join(TABLES))


if __name__ == "__main__":
    main()
