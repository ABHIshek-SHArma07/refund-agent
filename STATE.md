# Project State

_Update this before ending a session. It is the cold-start memory._

- **Milestone:** durable core — M5 (idempotency) working; fake provider next
- **Done:**
  - Stage A: six tables in `db/schema.sql` (runs, steps, checkpoints, idempotency, approvals, events), all constraints verified against the live DB.
  - Docs: `README.md`, `docs/plan.md`, `docs/tables.pdf`, `docs/schema-comments.pdf`.
  - Stage B: `steps.py` (7 pure functions), `store.py` (SQL only), `runner.py` (order + memory), `cli.py` (argparse).
  - Runner records `steps` + `checkpoints` in one transaction; resume skips completed steps via `latest_checkpoint`.
  - Idempotency claim wired: `claim_key` before `create_refund`, `complete_claim` after. Verified by simulated crash: step 4 reported `already claimed (succeeded), not repeated`, `attempts` stayed 1.
- **Next:**
  1. `providers/fake_payment.py` — counts refunds in a `provider` schema so tests can prove "one refund" without trusting the agent's tables.
  2. Approval gate (> $50 parks the run; `approve` command).
  3. Leases + `sweeper.py` (resume runs whose lease expired).
  4. `tests/test_crash_matrix.py` — subprocess, `CRASH_AT`, count refunds provider-side.
- **Blocked:** none
- **Tooling notes:**
  - Run the CLI with `uv run --no-sync refund-agent ...`; plain `uv run` can fail with `Access is denied` on `.venv` because OneDrive holds handles. Fix once with `uv sync --reinstall-package refund-agent`. Long-term: move the repo to `C:\dev\`.
  - Apply schema with `psql -U postgres -d refund_agent -v ON_ERROR_STOP=1 -f db/schema.sql` from the project root.
  - "Code language not supported" was Code Runner, not SQLTools. Use the `▷ Run on active connection` code lens.
  - SQLTools writes `db/.vscode/settings.json` containing the DB password; it is gitignored. Never commit it.
- **Frozen decisions:**
  - Phase 2 (self-healing, retrieval) deferred until the durable core passes all five checks.
  - Money in integer cents; $50.00 and below auto-executes; > $500 escalates to a human.
  - Idempotency keys are case-based (`case_T1001_O5001:refund`), never run-based.
  - PostgreSQL 17 native; no Docker, Redis, ORM, FastAPI, LangChain.
  - Decisions are persisted and never recomputed after a crash.
- **Open questions:** none
