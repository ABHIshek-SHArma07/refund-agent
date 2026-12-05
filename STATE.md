# Project State

_Update this before ending a session. It is the cold-start memory._

- **Milestone:** durable core complete; live model verified end-to-end on the fixtures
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
  - LLM: `llm.py` + `LLM_MODE=fake|live`; validated JSON, hard money tiers in code, escalate on any failure. Verified live with Groq `openai/gpt-oss-20b`: T1001 refund, T1002 refund + auto-charge, T1003 escalate (model skipped). The prompt does not receive the $50/$500 limits — the model judges policy only.
  - Tests: 68 passing — `test_crash_matrix.py` (31), `test_llm_validation.py` (21, offline), `test_cases.py` (14, offline), `test_console.py` (2, offline).
  - Demo cases: 12 fixtures (T1001–T1012) covering auto, approval, escalation, both deny reasons, and the exact $50.00/$50.01/$500.00/$500.01 boundaries. `refund-agent cases` lists them; `tools/demo_all.py` runs them all.
  - Demo window: `tools/demo_gui.py` — **Cases** tab (all 12 fixtures, expected outcome, run status, Run selected / Run all / Reset) and **Runs** tab (events, refunds, approve/reject). Work runs on a worker thread; widgets are only touched on the main thread.
  - Browser UI: `tools/web_ui.py` + `tools/web_ui.html` (stdlib `http.server`, no Flask). `/api/state` feeds three tables; per-case Run, Run all (background job + progress banner), approve/reject, sweep, reset. Binds to `127.0.0.1`; `--port`, `--no-browser`, `--selftest`. The HTML is re-read per request, so editing the page only needs a refresh.
  - Re-running a `done` or `failed` case is a no-op, so a rejected run cannot be resurrected by a stray retry.
- **Next:**
  1. Phase 2 (self-healing) only after the core stays green.
  2. Optional: `pay` command.
- **Blocked:** none
- **Tooling notes:**
  - Run with `uv run --no-sync ...`; plain `uv run` can hit `Access is denied` on `.venv` under OneDrive.
  - Reset the DB: `uv run --no-sync python tools/reset_db.py` (no psql path or password needed).
  - Console output replaces non-encodable characters instead of crashing (`console.safe_streams()`, called by the CLI, both demo UIs, and `demo_all.py`). This was a real bug: a live-model rationale with a non-ASCII character returned 500 mid-run from the web server.
  - `python` on PATH is system 3.14; use `uv run` or activate `.venv`.
  - Apply SQL: `psql -U postgres -d refund_agent -v ON_ERROR_STOP=1 -f db/schema.sql` and `-f db/providers.sql`.
  - `db/schema.sql` drops and recreates the agent's tables; `db/providers.sql` is separate and survives that.
  - Postgres password is still the installer default; change before real data.
  - `llm.py` pins `LLM_*` from `.env` at import (`_pin_model_config`), so host-exported `LLM_BASE_URL`/`LLM_MODEL` can't redirect the agent and cause a 401. `CRASH_AT` and `DATABASE_URL` keep normal env precedence.
- **Frozen decisions:**
  - Phase 2 (self-healing, retrieval) deferred until the durable core stays green.
  - Money in integer cents; ≤ $50.00 auto-executes; $50.01–$500 parks; > $500 escalates.
  - Idempotency keys are case-based, never run-based.
  - PostgreSQL 17 native; no Docker, Redis, ORM, FastAPI, LangChain.
  - Decisions are persisted and never recomputed after a crash.
  - The fake provider lives in its own `provider` schema so the agent cannot grade itself.
- **Open questions:** none
