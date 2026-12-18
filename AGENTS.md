# AGENTS.md

Working notes for coding agents (and humans) changing ReconAI.

## What this repo is

ReconAI is a payments ledger and reconciliation service: FastAPI + SQLAlchemy over PostgreSQL, an outbox worker, and a React operations dashboard. Phases 1-2 are built (ledger, signed webhook intake, payment lifecycle, outbox, dead-letter redrive, dashboard). Settlement matching, AI investigation and approvals are planned and are **not** in the code.

The README's status table is the source of truth. If you build a planned item, move it from the "Planned" column to "Built" in the same pull request.

## Setup, run, test

```bash
python -m venv .venv && source .venv/bin/activate     # Windows: py -3.12 -m venv .venv; .\.venv\Scripts\Activate.ps1
python -m pip install -e ".[dev]"
PYTHONPATH=backend python -m pytest                   # SQLite domain tests, fast
docker compose up --build                             # PostgreSQL + API + worker + dashboard on :8000
```

PostgreSQL integration tests need a database; the README's "Local development" section has the exact commands (`createdb`, `DATABASE_URL`, `TEST_DATABASE_URL`, `alembic upgrade head`).

## Where things live

- `backend/reconai/ledger/` - accounts, journals, posting service, balance projections.
- `backend/reconai/payments/` - webhook schema and signature verification, payment lifecycle, service layer.
- `backend/reconai/worker.py` - outbox worker: locking, retries, backoff, dead letters.
- `backend/reconai/main.py` - FastAPI app, operator routes, dashboard endpoints.
- `backend/migrations/versions/` - Alembic history.
- `backend/tests/` - domain tests (`test_*.py`) and PostgreSQL integration tests (`integration/`).
- `frontend/` - React + TypeScript dashboard (ledger, accounts, payments).
- `scripts/send_demo_payment.ps1` - signed demo event sender.

## Invariants to preserve

1. Money is `Decimal` / `NUMERIC`. Never introduce float arithmetic into a financial path.
2. Debits equal credits per posted transaction and currency. Posted entries are immutable; corrections are compensating transactions.
3. A posting, its balance projection and its source reference commit atomically.
4. Duplicate source events never create duplicate postings. Reusing an event id with a different body is rejected, not absorbed.
5. The ledger is authoritative; balance snapshots are rebuildable projections.
6. Reconciliation and any AI component may propose, never post. Only an authorized human action creates an adjustment.
7. Webhook signatures are verified against the raw request body, before parsing.
8. Never commit secrets. `RECONAI_*` values come from the environment or `.env` (git-ignored).

## Style

- Python 3.12, Ruff line length 100 (`python -m ruff check .`). Tests with pytest; new invariants get a test that fails without the change.
- Migrations are additive: add a new revision, never edit one that has run.
- Commits: imperative subject, body explains the ledger or payment behaviour affected.
