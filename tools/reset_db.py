"""Clear every table the demo touches, in dependency order. Dev/demo only.

Run from the project folder:

    uv run --no-sync python tools/reset_db.py

It uses DATABASE_URL from .env, so there is no psql path or password to type.
"""

from __future__ import annotations

from refund_agent import store


def main() -> None:
    store.reset_demo()
    print("cleared:", ", ".join(store.DEMO_TABLES))


if __name__ == "__main__":
    main()
