# Project State

_Update this before ending a session. It is the cold-start memory._

- **Milestone:** durable core complete; the AI decision is still a deterministic fake
- **Done:**
  - Schema: six tables (`runs`, `steps`, `checkpoints`, `idempotency`, `approvals`, `events`) + `provider.refunds`.
  - Runtime: `cli.py`, `runner.py`, `steps.py`, `store.py`, `sweeper.py`, `fake_payment.py`.
  - Checkpoints: step + checkpoint written in one transaction; resume skips recorded steps.
  - Idempotency: `claim_key` before the refund, `complete_claim` after; key is `case_<ticket>_<order>:refund`.
  - Reconciliation: a claim stuck at `claimed` asks the provider (`get(key)`) instead of assuming.
  - Crash points: `CRASH_AT=before_<step>` / `after_<step>`, 14 points, `os._exit(1)`.
  - Leases: `claim_lease` / `renew_lease`, 30 s, cleared by `finish_run`.
  - Sweeper: `refund-agent sweep` resumes runs whose lease expired.
  - Approval gate: > $50 parks as `pending_approval`; > $500 escalates; `pending` / `approve` / `reject` commands. Approving an escalation turns it into a refund.
  - `events`: lifecycle rows written on start, resume, park, approve/reject, finish, and sweeper takeover.
  - `attempts` on `idempotency` increments when a claim is refused, so a retried action is visible.
  - LLM: `llm.py` + `LLM_MODE=fake|live`; validated JSON, hard money tiers in code, escalate on any failure.
  - Tests: `tests/test_crash_matrix.py` — 31 passing (14 crash points, rerun, approval, escalation).
- **Next:**
  1. Try `LLM_MODE=live` with a real key and a real endpoint; confirm the model's answer matches the fake on the fixture cases.
  2. Optional: `pay` command or a Tkinter demo window for the provider.
  3. Phase 2 (self-healing) only after the core stays green.
- **Blocked:** none
- **Tooling notes:**
  - Run with `uv run --no-sync ...`; plain `uv run` can hit `Access is denied` on `.venv` under OneDrive.
  - `python` on PATH is system 3.14; use `uv run` or activate `.venv`.
  - Apply SQL: `psql -U postgres -d refund_agent -v ON_ERROR_STOP=1 -f db/schema.sql` and `-f db/providers.sql`.
  - `db/schema.sql` drops and recreates the agent's tables; `db/providers.sql` is separate and survives that.
  - Postgres password is still the installer default; change before real data.
- **Frozen decisions:**
  - Phase 2 (self-healing, retrieval) deferred until the durable core stays green.
  - Money in integer cents; ≤ $50.00 auto-executes; $50.01–$500 parks; > $500 escalates.
  - Idempotency keys are case-based, never run-based.
  - PostgreSQL 17 native; no Docker, Redis, ORM, FastAPI, LangChain.
  - Decisions are persisted and never recomputed after a crash.
  - The fake provider lives in its own `provider` schema so the agent cannot grade itself.
- **Open questions:** none
