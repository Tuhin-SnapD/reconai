# ReconAI

**A payments ledger and reconciliation service: immutable double-entry journals, signed webhook intake, an idempotent payment lifecycle, and a transactional outbox.**

[![CI](https://github.com/Tuhin-SnapD/reconai/actions/workflows/central-ci.yml/badge.svg)](https://github.com/Tuhin-SnapD/reconai/actions/workflows/central-ci.yml)
[![License: MIT](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)
[![Python 3.12+](https://img.shields.io/badge/python-3.12%2B-blue.svg)](pyproject.toml)
[![Status](https://img.shields.io/badge/status-phases%201--2%20built-orange.svg)](#what-works-today)

ReconAI is what you want when a settlement file disagrees with the ledger. Money movement is deterministic and auditable: every posting is balanced and immutable, every duplicate event is rejected or absorbed, every failed event is recoverable. An AI investigation assistant is planned for a later phase, and it will never be able to post to the ledger.

> **Status: phases 1–2 are built.** The ledger, signed webhook intake, payment lifecycle, outbox worker, dead-letter redrive, and an operations dashboard work today. Settlement matching, AI investigation, and human approvals are not implemented. The table below is the honest split, and [Current limitations](#current-limitations) lists the rest.

## Quickstart

Requires Docker with Docker Compose. Nothing else.

```bash
git clone https://github.com/Tuhin-SnapD/reconai.git
cd reconai
docker compose up --build
```

Then open:

- <http://localhost:8000/> — operations dashboard (ledger, accounts, payments)
- <http://localhost:8000/docs> — OpenAPI reference
- <http://localhost:8000/health> — health check

The API applies Alembic migrations on start. The Compose stack runs PostgreSQL, the API with the dashboard, and a payment outbox worker.

Send a signed demo authorization and capture through the running stack (Windows PowerShell):

```powershell
$env:RECONAI_WEBHOOK_SECRET = "local-webhook-secret-change-me"
.\scripts\send_demo_payment.ps1
```

The script prints the payment reference; the resulting journal is immutable ledger data in your local database.

Run the test suite:

```bash
python -m pip install -e ".[dev]"
PYTHONPATH=backend python -m pytest
```

## What works today

| Area | Built | Planned |
|---|---|---|
| Ledger | Accounts, balanced double-entry postings, immutable posted entries, compensating reversals, rebuildable balance snapshots, PostgreSQL invariant triggers | — |
| Payment intake | `POST /v1/webhooks/{provider}` with HMAC-SHA256 signatures over the raw body, duplicate detection, `authorized` / `captured` / `refunded` / `failed` / `cancelled` lifecycle | Provider-specific adapters (the envelope is normalized before the ledger) |
| Async processing | Transactional outbox, single-transaction posting, retry with exponential backoff, dead-letter state, manual redrive from the dashboard | Kafka transport (the worker polls PostgreSQL today) |
| Reconciliation | — | CSV and gateway settlement ingestion, deterministic matching, mismatch classification, evidence batches |
| AI investigation | — | Read-scoped tools, evidence-grounded reports, confidence and escalation |
| Approvals and auth | Operations shared key for dead-letter redrive | Per-user auth, roles (operator / investigator / approver / admin), approval workflow, append-only audit trail |
| Observability | Health endpoint, structured errors | OpenTelemetry traces, Prometheus metrics, Grafana dashboards |

## How it works

```mermaid
flowchart LR
  UI[React operations dashboard] --> API[FastAPI]
  GW[Gateway webhooks] --> API
  API --> DB[(PostgreSQL)]
  DB --> OUT[Transactional outbox]
  OUT --> W[Payment worker]
  W --> DB
```

The API and the worker are separate processes over one PostgreSQL database. A webhook is verified, stored, and enqueued in the same transaction that records it; the worker locks the outbox row and the payment row, posts the journal, and marks the event processed in a single transaction. If the post fails, the event is retried with backoff and eventually dead-lettered, where an operator can redrive it.

Planned phases add Kafka as the transport, then settlement reconciliation, then the investigation assistant, then approvals (see the [roadmap](#roadmap)).

## Financial model

Each posted ledger transaction contains one or more debit and credit entries in a single currency. Amounts use Python `Decimal` and PostgreSQL `NUMERIC`; floating-point arithmetic is never used for money.

The posting boundary enforces these invariants:

1. Total debits equal total credits for every posted transaction and currency.
2. Posted transactions and entries are immutable. Corrections are compensating transactions that reference the original.
3. A posting, its account balance projection updates, and its source reference commit atomically.
4. Duplicate source events cannot create duplicate financial postings.
5. Concurrent postings lock affected accounts in a stable order. Ledger entries are authoritative; balance snapshots are rebuildable projections.

Payment state is separate from accounting state: an authorization can change payment state without posting a journal. Captures debit the configured account and credit the second; refunds post the exact opposite entries. Foreign-exchange activity is modeled as linked, balanced transactions with explicit clearing accounts rather than mixing currencies in one journal.

## Payment event intake

`POST /v1/webhooks/{provider}` accepts ReconAI's normalized payment event envelope and requires an `X-ReconAI-Signature` header containing `sha256=<hex HMAC-SHA256 of the exact raw request body>`. Set `RECONAI_WEBHOOK_SECRET` before sending events.

- `event_id` is the provider's stable webhook identifier. A replay with the same ID and payload is acknowledged without re-enqueueing; reusing an ID with a different body is rejected.
- `operation_id` is the stable capture/refund operation identifier when the provider supplies one.
- Monetary values must be decimal strings.
- Create ledger accounts matching `RECONAI_CAPTURE_DEBIT_ACCOUNT_CODE` and `RECONAI_CAPTURE_CREDIT_ACCOUNT_CODE` before processing capture or refund events.

Dead-letter events can be requeued from the Payments view. The dashboard prompts for `RECONAI_OPERATIONS_SECRET` and keeps the key in memory for that browser session only. Redrive preserves lifetime attempts, increments a manual retry counter, and resets only the consecutive-failure counter. This shared-key guard is not full authentication or role-based access control.

## Local development

Requirements: Python 3.12+ and Docker with Docker Compose.

```bash
python -m pip install -e ".[dev]"
PYTHONPATH=backend python -m pytest
```

SQLite is used for fast domain tests. PostgreSQL integration tests verify deferred balancing constraints, posted-entry immutability, concurrent idempotent posting, and concurrent outbox workers. To run those, create a separate test database once, apply the latest migration, then run the suite:

```bash
docker compose exec -T postgres createdb -U reconai reconai_test
export DATABASE_URL="postgresql+psycopg://reconai:local-dev-only@localhost:5432/reconai_test"
export TEST_DATABASE_URL="$DATABASE_URL"
python -m alembic upgrade head
python -m pytest
```

## Repository layout

```text
backend/reconai/
  ledger/        # Accounts, journals, posting, balances
  payments/      # Payment lifecycle, webhook ingestion, signature verification
  worker.py      # Outbox worker: retries, backoff, dead letters
  main.py        # FastAPI application and dashboard routes
backend/migrations/   # Alembic history
backend/tests/        # Domain tests and PostgreSQL integration tests
frontend/             # React + TypeScript operations dashboard
scripts/              # Demo payment script
```

## Roadmap

| Phase | Scope | Status |
|---|---|---|
| 1 | Ledger foundation: schema, accounts, balanced postings, reversals, immutability, balance reads | Built |
| 2 | Payment ingestion: signed webhooks, idempotency, lifecycle, outbox/inbox, retries, dead letters | Built |
| 3 | Settlement and reconciliation: CSV ingestion, deterministic matching, batches, evidence, mismatch classes | Planned |
| 4 | AI investigation: provider adapter, read-scoped tools, evidence-grounded reports, confidence, escalation | Planned |
| 5 | Approval and execution: roles, human review, audit trail, atomic idempotent adjustments | Planned |
| 6 | Operations: Kafka transport, tracing, Grafana dashboards, failure exercises, deployment docs | Planned |

## Current limitations

Phases 1 and 2 implement ledger accounts, balanced postings, idempotent source references, compensating reversals, rebuildable balance snapshots, PostgreSQL invariant triggers, signed normalized webhook intake, duplicate event detection, payment lifecycle state, atomic outbox processing, retry/backoff, dead-letter redrive with a separate operations key, and dashboard views for ledger, accounts, and payments.

Not implemented: Kafka and Redis transport, reconciliation batches and CSV matching, the AI investigation workflow, per-user authentication and role-based approvals, distributed tracing, and production Grafana dashboards. Webhook receipt uses HMAC authentication. Dead-letter redrive checks `RECONAI_OPERATIONS_SECRET`; other operator APIs have no authentication yet. Do not expose the current API publicly until those controls and deployment hardening exist.

## License

MIT, see [LICENSE](LICENSE).
