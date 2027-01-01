# ReconAI

**An AI-assisted payments ledger and reconciliation platform for financial operations.**

ReconAI is designed to make payment processing, accounting, settlement reconciliation, and discrepancy investigation reliable and auditable. Its core is an immutable double-entry ledger. Deterministic services handle money movement and matching; an AI assistant gathers evidence and drafts recommendations for a human to review.

> **Project status:** Phases 1 and 2 are implemented: the immutable ledger foundation, signed payment webhook intake, an idempotent payment lifecycle, a transactional database outbox worker, and an operations dashboard. Settlement reconciliation, AI investigation, and human approvals remain planned phases.

## The short version

**Problem.** Payment webhooks arrive twice, out of order, or with a signature you cannot trust, and the ledger underneath still has to balance. Retrofitting that into an application database is where double-counted captures come from.

**Number.** **34 tests pass on SQLite in 14 seconds**, covering balanced postings, duplicate delivery, signed intake, outbox retries and dead-letter redrive; 6 more run against PostgreSQL and are skipped unless you point `TEST_DATABASE_URL` at one. Reproduce:

```bash
python -m pip install -e ".[dev]"
PYTHONPATH=backend python -m pytest
```

**For.** Backend engineers building payment intake and a double-entry ledger who want the invariants enforced by the database and the tests, not by convention.

**Demo.** `docker compose up --build`, then `http://localhost:8000/` for the operations dashboard (ledger, accounts, payments) and `/docs` for the API.

**Status, plainly.** Phases 1 and 2 are built: ledger accounts and balanced postings, signed webhook intake, idempotent payment lifecycle, transactional outbox worker, dead-letter redrive. Settlement reconciliation, AI investigation and role-based approvals are not built yet. If you need reconciliation today, use something that has it.

### Instead of

| Instead of | Use it when | This is for |
|---|---|---|
| An existing ledger platform (Blnk, Formance and similar) | You want a ledger service to adopt as-is | Payment event intake, idempotency and outbox semantics written in your own Python service, with the schema and tests in front of you |
| Recording postings in application tables | You have one payment provider and no reconciliation requirement | Deferred balance constraints, immutable posted entries and duplicate-event handling enforced in the database |
| A spreadsheet reconciliation | Volume is tiny and a human checks it | An auditable trail from webhook to ledger entry that a reviewer can replay |

---

## Product goals

- Preserve financial correctness with balanced, immutable, double-entry journals.
- Process payment events safely under duplicate delivery, retries, and out-of-order arrival.
- Reconcile internal ledger activity against gateway reports and bank settlement files.
- Give operations teams traceable evidence and useful investigation workflows.
- Keep AI recommendations reviewable and prevent AI systems from changing the ledger.
- Make failures observable, recoverable, and safe to retry.

## Architecture

\`\`\`mermaid
flowchart LR
 UI[React operations dashboard] --> API[FastAPI]
 GW[Gateway webhooks] --> API
 API --> DB[(PostgreSQL)]
 API --> Redis[(Redis)]
 DB --> OUT[Transactional outbox]
 OUT --> K[Kafka]
 K --> PW[Payment worker]
 K --> RW[Reconciliation worker]
 K --> IW[Investigation worker]
 K --> AW[Adjustment worker]
 PW --> DB
 RW --> DB
 IW --> DB
 IW --> LLM[LLM provider adapter]
 AW --> DB
 API -. traces and metrics .-> OBS[OpenTelemetry]
 PW -. traces and metrics .-> OBS
 RW -. traces and metrics .-> OBS
 IW -. traces and metrics .-> OBS
 OBS --> P[Prometheus]
 P --> G[Grafana]
\`\`\`

PostgreSQL is the system of record for payments, ledger postings, reconciliation results, approvals, and audit history. Kafka transports asynchronous work using at-least-once delivery. The transactional outbox prevents a committed database change from being lost before publication; consumer inbox records make replays safe. Redis may support caching, rate limiting, and short-lived coordination, but never determines whether money moved.

The initial implementation is a modular Python application with separate API and worker processes. This keeps domain rules centralized while allowing asynchronous workloads to scale independently.

## Financial model

Each posted ledger transaction contains one or more debit and credit entries in a single currency. Amounts use Python \`Decimal\` and PostgreSQL \`NUMERIC\`; floating-point arithmetic is not used for money.

The posting boundary enforces these invariants:

1. Total debits equal total credits for every posted transaction and currency.
2. Posted transactions and entries are immutable. Corrections use compensating transactions that reference the original.
3. A posting, its account balance projection updates, and its source reference commit atomically.
4. Duplicate source events cannot create duplicate financial postings.
5. Concurrent postings lock affected accounts in a stable order. Ledger entries remain authoritative; balance snapshots are rebuildable projections.

Payment lifecycle state is separate from accounting state. For example, an authorization may change payment state without posting a journal. Capture, refund, reversal, and settlement behavior is explicit and traceable. Foreign-exchange activity uses linked, balanced transactions and explicit clearing accounts rather than mixing currencies in one journal.

## Reconciliation

The first source adapter is CSV, with a normalized input model for adding gateway APIs and other settlement formats later. Ingestion validates file structure, retains a content hash, and records source row references. Matching uses stable transaction IDs and external references first, then amount, currency, timestamps, and settlement references. Partial or grouped settlements are represented explicitly.

Each reconciliation batch persists its inputs, matching rules, evidence, and results. Differences are classified (for example, missing, duplicate, amount mismatch, timing difference, or unexpected fee), assigned severity, and tracked through investigation. Reconciliation never writes ledger adjustments automatically.

## AI-assisted investigation

The investigation agent operates through application-owned, read-scoped tools for transaction details, gateway events, settlement data, similar discrepancies, explanation drafting, and adjustment proposals. It has no arbitrary SQL capability and no ledger mutation tool.

- Findings cite stable IDs for records retrieved from the database.
- Reports distinguish verified facts from hypotheses and include confidence.
- Provider timeouts, malformed output, missing evidence, and low confidence lead to retry or human escalation.
- Every tool call and state transition is audited.
- A proposed adjustment is validated against ledger rules and remains a draft until a separately authenticated, authorized human approves it.
- Execution revalidates authorization, proposal state, accounting invariants, and prior execution in one atomic operation.

The workflow is explicit: \`queued → gathering evidence → analyzing → report ready / escalated → human review → approved / rejected → executed\` (when applicable). The agent cannot approve its own recommendation.

## Technology

| Area | Planned technology |
|---|---|
| API and workers | Python 3.12+, FastAPI, SQLAlchemy 2, Pydantic |
| Financial and operational data | PostgreSQL |
| Event transport | Kafka, transactional outbox and consumer inbox |
| Cache and coordination | Redis |
| AI integration | Provider abstraction, structured outputs, controlled tool calling |
| Web application | React, TypeScript, Tailwind CSS |
| Observability | OpenTelemetry, Prometheus, Grafana, structured logs |
| Testing | pytest, integration tests, Hypothesis, failure-injection scenarios |
| Local infrastructure | Docker and Docker Compose |

## Security and operations

The design separates operator, investigator, approver, and administrator permissions. Approval is a distinct authenticated action; the proposal creator cannot approve their own proposal. Sensitive actions and state transitions are written to an append-only audit trail. Webhook signatures are verified against the raw request body. Secrets are supplied through the deployment environment or a secrets manager, never committed to source control.

Correlation IDs and distributed traces connect API requests, outbox publication, Kafka consumers, database operations, and AI-provider calls. Operational dashboards are planned for payment latency, event retries and dead letters, reconciliation duration and mismatch classes, AI latency and failures, and approval turnaround time.

## Repository layout

The planned codebase will follow domain boundaries similar to:

\`\`\`text
backend/
 app/
 api/ # HTTP routes, auth, request schemas
 ledger/ # Accounts, journals, posting, balances
 payments/ # Payment lifecycle and webhook ingestion
 reconciliation/ # File adapters, matching, batches
 investigations/ # AI tools, reports, workflow state
 approvals/ # Authorization and adjustment execution
 workers/ # Kafka consumers and outbox publisher
 observability/ # Logging, metrics, tracing
 migrations/
 tests/
frontend/ # React operations console
infra/ # Compose, Prometheus, Grafana configuration
docs/ # Architecture, schema, threat model, runbooks
\`\`\`

## Implementation roadmap

1. **Ledger foundation:** schema, account model, balanced posting, reversals, immutable entries, and balance reads.
2. **Payment ingestion:** idempotency, signed webhooks, lifecycle transitions, outbox/inbox, retries, and dead letters.
3. **Settlement and reconciliation:** CSV ingestion, deterministic matching, batches, evidence, and mismatch classifications.
4. **AI investigation:** provider adapter, controlled tools, evidence-grounded reports, confidence, and escalation.
5. **Approval and execution:** role-based access, human review, audit trail, and atomic idempotent adjustment posting.
6. **Operations and hardening:** dashboard, observability, failure exercises, sample data, and deployment documentation.

Each phase will add focused automated coverage for its invariants and failure cases before the next phase begins.

## Documentation plan

The project will include architecture and event-flow diagrams, an ER diagram and schema reference, ledger accounting rules, API contracts, AI tool and state-machine design, a threat model, failure and recovery guidance, test strategy, and local deployment instructions.

## Local development

Requirements: Python 3.12+ and Docker with Docker Compose.

Start the PostgreSQL database and API:

\`\`\`powershell
docker compose up --build
\`\`\`

The API applies Alembic migrations before starting. The Compose stack includes PostgreSQL, the API/dashboard, and a payment outbox worker. Visit \`http://localhost:8000/\` for the operations dashboard, \`http://localhost:8000/docs\` for the interactive API reference, and \`http://localhost:8000/health\` for the health endpoint.

### Payment event intake

\`POST /v1/webhooks/{provider}\` accepts ReconAI's normalized payment event envelope and requires an \`X-ReconAI-Signature\` header containing \`sha256= \`. Configure \`RECONAI_WEBHOOK_SECRET\` before sending events. The provider adapter contract intentionally normalizes provider-specific webhook formats before they reach the ledger.

Supported event types are \`payment.authorized\`, \`payment.captured\`, \`payment.refunded\`, \`payment.failed\`, and \`payment.cancelled\`. Monetary values must be decimal strings. \`event_id\` is the provider's stable webhook identifier; \`operation_id\` is the stable capture/refund operation identifier when the provider supplies one. Replays with the same ID and payload are acknowledged without re-enqueueing. Reusing an ID with a different body is rejected.

Create ledger accounts matching \`RECONAI_CAPTURE_DEBIT_ACCOUNT_CODE\` and \`RECONAI_CAPTURE_CREDIT_ACCOUNT_CODE\` before processing capture/refund events. Captures debit the configured account and credit the second account; refunds post the exact opposite entries. The worker locks outbox and payment rows, posts the ledger entry and marks the event processed in one database transaction, and retries failures with exponential backoff before moving the event to the dead-letter state. Authorization/failure/cancellation events update payment state without posting money. The worker uses PostgreSQL polling for this phase; Kafka transport is still planned.

Dead-letter events can be requeued from the Payments view. The dashboard prompts for \`RECONAI_OPERATIONS_SECRET\` and keeps the key in memory for that browser session only. Redrive preserves lifetime attempts, increments a manual retry counter, and resets only the consecutive-failure counter. Configure a unique operations secret before using this on any shared environment; this is a simple shared-key guard, not full user authentication or role-based access control.

To create demo accounts and send a signed authorization plus capture through the running local stack, run \`.\scripts\send_demo_payment.ps1\` from PowerShell. It uses \`RECONAI_WEBHOOK_SECRET\` from the environment or local \`.env\` file and then prints the payment reference. The resulting sample journal is immutable ledger data in the local development database.

Run the test suite locally:

\`\`\`powershell
python -m pip install -e ".[dev]"
$env:PYTHONPATH = "backend"
python -m pytest
\`\`\`

SQLite is used for fast domain tests. PostgreSQL integration tests verify deferred balancing constraints, posted-entry immutability, concurrent idempotent posting, and concurrent outbox workers. To run those checks, create a separate test database once, apply the latest migration, then run the suite:

\`\`\`powershell
docker compose exec -T postgres createdb -U reconai reconai_test
$env:DATABASE_URL = "postgresql+psycopg://reconai:local-dev-only@localhost:5432/reconai_test"
$env:TEST_DATABASE_URL = $env:DATABASE_URL
python -m alembic upgrade head
python -m pytest
\`\`\`

The PostgreSQL schema adds deferred database checks for balanced journals plus triggers that reject mutation of posted transactions and entries.

## Current limitations

Phases 1 and 2 implement ledger accounts, balanced postings, idempotent source references, compensating reversals, rebuildable balance snapshots, PostgreSQL invariant triggers, signed normalized webhook intake, duplicate event detection, payment lifecycle state, atomic outbox processing, retry/backoff, dead-letter redrive with a separate operations key, and dashboard views for ledger, accounts, and payments. The payment worker uses PostgreSQL polling; Kafka/Redis, reconciliation batches and CSV matching, AI investigation, full authenticated role-based approvals, distributed tracing, and production Grafana dashboards are not yet implemented. Webhook receipt uses HMAC authentication. Dead-letter redrive checks \`RECONAI_OPERATIONS_SECRET\`; other operator APIs do not yet have authentication or role-based authorization. Do not expose the current API publicly until those controls and deployment hardening are added.

## License

MIT, see LICENSE

## Getting ReconAI

- Source: clone `https://github.com/Tuhin-SnapD/reconai` and run the local stack described above.
- Container images are built from the `Dockerfile` in this repository, and CI builds them on every push.

## Feedback and issues

Bugs and feature requests go to the issue tracker: <https://github.com/Tuhin-SnapD/reconai/issues/new/choose>. Please do not report security problems publicly - see [SECURITY.md](SECURITY.md) for private reporting through GitHub Security Advisories.

## Contributing

[CONTRIBUTING.md](CONTRIBUTING.md) covers the process: fork, branch, add tests for new behaviour, run the checks below, then open a pull request against `main`. Pull requests run the same CI as `main` (ruff, pytest, Docker build, Trivy filesystem scan, and the frontend checks) before review.

## Build and test

- Run the stack: `docker compose up --build`
- Backend tests: `cd backend && python -m pytest`
- Python lint: `python -m ruff check .`
- Frontend: `cd frontend && npm ci && npm run build`

## Supported versions

`main` is the only supported line. Fixes land there and ship in the next build. See [SECURITY.md](SECURITY.md).

## License

MIT - see [LICENSE](LICENSE).
