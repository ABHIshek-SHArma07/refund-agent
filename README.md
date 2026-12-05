# refund-agent

An AI refund agent that can crash at any moment, resume where it stopped, never refund twice, and asks a human before moving real money.

The interesting part is not the model. It is the runtime around it: checkpoints, idempotency keys, leases, and an approval gate — all enforced by PostgreSQL constraints rather than by hope.

> **The guarantee:** every eligible case ends with exactly one refund. Never two. Never zero by accident.
> Unknown states are flagged for a human, never silently ignored.

**Status:** durable core complete — crash points, leases, sweeper, approval gate, and a 68-test suite all passing (31 crash/recovery, 21 model-answer validation, 14 demo-case checks, 2 console checks). Step 3 calls a real model through any OpenAI-compatible endpoint (verified live with Groq `openai/gpt-oss-20b`), and falls back to a deterministic fake when no key is set. Two thin demo front ends sit on top of the same `store`/`runner` functions: a Tkinter window and a local browser page.

---

## What the AI does (and does not do)

Exactly one step calls a model: `decide_refund`. Given an order and the policy that applied on its purchase date, it returns:

```json
{ "decision": "refund", "reason": "damaged on arrival", "confidence": 0.92 }
```

`LLM_MODE=fake` (the default) answers with deterministic rules. `LLM_MODE=live` calls the model; any transport error, invalid JSON, or unknown decision becomes `escalate` — a human, never a guess. The model never sees the money limits: those are enforced in code before and after it.

Everything else is ordinary deterministic code:

```
read_ticket → lookup_order → check_policy → decide_refund
            → create_refund → send_email → close_case
```

Hard rules the model cannot break:

- It **recommends**; it never moves money.
- Its output is validated against a fixed schema, then **persisted**. After a crash, the decision is read back and **never recomputed** — otherwise the action taken would not match the action audited.
- It never gets an unbounded `refund(amount)` tool. The amount comes from the order, not from the model.

## Money policy

| Amount / condition | Action |
| --- | --- |
| ≤ $50.00 and clear policy match | auto-execute |
| $50.01 – $500.00 | park in `pending_approval`, wait for a human |
| > $500.00 | escalate: parks for a human; approval turns it into a refund, rejection closes it |

Fraud and legal flags are not modelled yet; they would join the escalate path.

Money is stored in **integer cents** (`amount_cents`), never floats — `$50.00` is `5000`, and the boundary is `<= 5000`, with no rounding ambiguity.

---

## Architecture

```
CLI, demo window, demo page   (thin: parse input, call the runner/store)
  └── Runner
        ├── 7 step functions
        ├── Store            Postgres: step + checkpoint in one transaction
        ├── Tool wrapper     idempotency claim before every side effect
        ├── Approval gate    amount > $50 blocks until a human decides
        └── Sweeper          resumes runs whose lease expired
```

### The failure this is built for

Any code that calls a payment provider has an unavoidable gap:

```
1. record "I am about to refund"     ← atomic
2. call the provider                 ← money moves HERE
3. record "it succeeded"             ← atomic
```

The process can die between any two of those. Afterwards the true state is unknown: the call may never have left, may have succeeded, or may have timed out. Retrying blindly is how customers get paid twice. The runtime makes retries safe.

---

## Data model

```mermaid
erDiagram
    runs ||--o{ steps : "has"
    runs ||--o{ checkpoints : "state after step"
    runs ||--o{ idempotency : "claims money actions"
    runs ||--o{ approvals : "human gate"
    runs ||--o{ events : "lifecycle"

    runs {
        bigint id PK
        text case_id UK
        text status
        text lease_owner
        timestamptz lease_expires_at
    }
    steps {
        bigint id PK
        bigint run_id FK
        int idx
        text kind
        jsonb input
        jsonb output
        text status
    }
    checkpoints {
        bigint id PK
        bigint run_id FK
        int idx
        jsonb state
    }
    idempotency {
        bigint id PK
        text key UK
        bigint run_id FK
        int amount_cents
        text status
        text provider_refund_id
        int attempts
    }
    approvals {
        bigint id PK
        bigint run_id FK
        int amount_cents
        text status
        text decided_by
        timestamptz decided_at
    }
    events {
        bigint id PK
        bigint run_id FK
        text type
        jsonb payload
    }
```

| Table | Why it exists |
| --- | --- |
| `runs` | One row per case (`case_id UNIQUE`) so a retry cannot start the same case twice. Holds the lease that lets a dead worker's case be picked up again. |
| `steps` | The record of what the agent did — input, output, status. `UNIQUE (run_id, idx)` means a step cannot be recorded twice. |
| `checkpoints` | Minimal state after a step. The newest one tells the runner where to resume. |
| `idempotency` | A claim written **before** the provider call, keyed by case so a retry collides. This unique key is what prevents the double refund. |
| `approvals` | Who approved what, when, and why — so a resumed run can tell "approved" from "still waiting". |
| `events` | Append-only facts (`delivered`, `payment.captured`) that decisions can be checked against. |

A printable one-page version lives in [`docs/tables.pdf`](docs/tables.pdf) (source: [`docs/tables.html`](docs/tables.html)).

### Why the idempotency key is case-based

```
case_T1001_O5001:refund      ← names the real-world action
run_7f3a9c:refund            ← useless: every retry makes a new run id
```

A retry is a new run. If the key contained the run id, every retry would be a fresh key and pay again. The key names the action, and the action must collide.

---

## Crash matrix

The acceptance test kills the process at each step boundary and counts refunds **on the fake provider's side**, not in the agent's own tables.

| Crash point | What the DB knows | Resume behaviour | Outcome |
| --- | --- | --- | --- |
| Before the claim | step not started | create once | 1 refund |
| After the claim, before the provider call | key `claimed`, no provider row | ask the provider, then charge | 1 refund |
| After the provider call, before recording | key `claimed`, provider has the row | reuse the provider's refund | 1 refund |
| After the refund step is recorded | refund step done | skip, send email | 1 refund, 1 email |
| During email | email step not recorded | send email | 1 email |
| After email, before close | steps done | close the case | done |
| Never restarted | status `running`, lease expires | sweeper resumes | done |

There is no `kill -9` equivalent on Windows, so the runner exits at a **named crash point** when `CRASH_AT` is set: `before_<step>` or `after_<step>` for each of the seven steps — for example `before_create_refund`, `after_send_email`.

**Honest limit:** if a provider offered neither idempotency nor query-by-key, the correct outcome is `unknown` and a human — not a guess. That is a designed behaviour, not a failure.

---

## Getting started

Prerequisites: Python 3.12, [uv](https://docs.astral.sh/uv/), PostgreSQL 17 running locally.

```powershell
# 1. dependencies
uv sync

# 2. configuration
Copy-Item .env.example .env      # then edit DATABASE_URL if needed

# 3. create the database (once)
createdb -U postgres refund_agent

# 4. apply the schema
psql -U postgres -d refund_agent -v ON_ERROR_STOP=1 -f db/schema.sql
psql -U postgres -d refund_agent -v ON_ERROR_STOP=1 -f db/providers.sql

# 5. tests
uv run pytest -q
```

Then try it:

```powershell
uv run refund-agent run T1001 O5001     # $89: parks for approval
uv run refund-agent pending
uv run refund-agent approve 1
uv run refund-agent sweep

# optional: browse and run the cases from a window
uv run python tools/demo_gui.py

# or in a browser (standard library only, no Flask)
uv run python tools/web_ui.py            # opens http://127.0.0.1:8000

# wipe the demo data (no psql path needed)
uv run python tools/reset_db.py
```

### Demo cases

`uv run refund-agent cases` prints the same list.

| Ticket | Order | Amount | Issue | Expected |
| --- | --- | --- | --- | --- |
| T1001 | O5001 | $89.00 | damaged, 21d | refund → parks for approval |
| T1002 | O5002 | $25.00 | damaged, 21d | refund → auto |
| T1003 | O5003 | $600.00 | damaged, 4d | escalate → parks |
| T1004 | O5004 | $40.00 | shipping, 10d | deny (not covered) |
| T1005 | O5005 | $30.00 | damaged, 45d | deny (outside window) |
| T1006 | O5006 | $120.00 | damaged, 5d | refund → parks |
| T1007 | O5007 | $50.00 | damaged, 3d | refund → auto (exactly the limit) |
| T1008 | O5008 | $50.01 | damaged, 3d | refund → parks (one cent over) |
| T1009 | O5009 | $500.00 | damaged, 3d | refund → parks (exactly the ceiling) |
| T1010 | O5010 | $500.01 | damaged, 3d | escalate (one cent over) |
| T1011 | O5011 | $75.00 | changed mind, 5d | deny (not covered) |
| T1012 | O5012 | $60.00 | damaged, 31d | deny (one day outside) |

Purchase dates are relative to today, so the window cases never go stale. Approvals are left pending on purpose.

Run them all at once:

```powershell
uv run python tools/demo_all.py --reset   # clean board, then every case
uv run python tools/demo_all.py           # add to the existing board
```

The window has two tabs. **Cases** lists all 12 with the policy's expected outcome and their last run status: select one and press *Run selected*, or *Run all 12*. **Runs** shows events and provider refunds, with Approve/Reject. Work happens on a background thread, so the window stays responsive.

The browser page shows the same three tables — cases, runs, provider refunds — with a *Run* button per case, *Run all*, *Approve*/*Reject* on parked runs, *Sweep*, and *Reset board*. It is a single HTML file served by `http.server`; there is no framework and no build step. It binds to `127.0.0.1` only, so it is a local demo, not a deployed service. Flags: `--port 8000`, `--no-browser`, `--selftest`.

Re-running a case that is already `done` or `failed` is a no-op; use *Reset board* to start over. Both front ends call the same functions as the CLI, so nothing in them can bypass the gate.

`db/schema.sql` is a **dev rebuild script**: it drops and recreates every table. Never run it against data you care about. Real changes will go in numbered migration files.

> **Note:** the local superuser password is the installer default. Change it before this holds anything real.

## Roadmap

| # | Milestone | Status |
| --- | --- | --- |
| 1 | Schema: six tables, constraints, indexes | ✅ |
| 2 | Runner + fake steps + fake LLM, one run visible as rows | ✅ |
| 3 | Checkpoints + resume from the last completed step | ✅ |
| 4 | Idempotency claims + provider-side counting | ✅ |
| 5 | LLM decision, validation, eval set | ✅ (live-verified; 21 offline validation tests) |
| 6 | Approval gate + `approve` command | ✅ |
| 7 | Leases + sweeper | ✅ |
| 8 | Crash matrix + chaos runs | ✅ (68 tests) |

Self-healing (detectors, repair ledger, failure clustering, retrieval over versioned policies) is deliberately **deferred** until the durable core passes its five checks. No vector database, no FAISS, no multi-agent anything until then.

## Non-goals

Web UI as a product, dashboards, Docker, Redis, ORM, LangChain, vector search (phase 1), fine-tuning, real payment provider (a fake provider is used; Stripe test mode is optional at the end). The window and the browser page are local demos only: no accounts, no hosting, bound to `127.0.0.1`.

## Design decisions worth defending

- **PostgreSQL, not Redis or a queue service.** Every guarantee needed is a database guarantee: atomic transactions, `UNIQUE` constraints, row locks, `SKIP LOCKED`, leases. One dependency, and every mechanism is inspectable.
- **Constraints over application checks.** `UNIQUE (key)` cannot be raced. A `if not exists: call()` in Python can.
- **Leases over lock flags.** A crashed process cannot clear a boolean. A timestamp expires by itself, which is what makes unattended recovery possible.
- **Fake provider in a separate schema.** The agent must not be able to grade its own homework; the crash tests count refunds where the agent can't write.
- **Deterministic first.** Every step except the decision is plain code, so failures are reproducible and tests are cheap.

---

## Repository layout

```
db/schema.sql            six tables (dev rebuild script)
db/providers.sql         the fake payment provider's own books
docs/tables.pdf          one-page reference
src/refund_agent/        cli, runner, steps, store, sweeper, fake_payment, llm, console
tools/demo_gui.py        Tkinter window: cases, runs, approvals, provider refunds
tools/web_ui.py          local browser UI (stdlib http.server); page in web_ui.html
tools/demo_all.py        run every built-in case, then print a summary
tools/reset_db.py        clear demo data without psql
tests/                   68 tests: reference model, crash matrix, LLM validation, demo cases, console
LICENSE                  MIT
STATE.md                 cold-start notes: what's done, what's next
```

## License

MIT — see [`LICENSE`](LICENSE). Use it, learn from it, build on it.
