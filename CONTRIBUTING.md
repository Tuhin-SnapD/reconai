# Contributing to ReconAI

ReconAI is a ledger first: the interesting contributions are the ones that make money movement more provably correct.

## Good first contributions

- A test for an invariant that is documented but not covered (concurrent postings on the same account, a redelivered capture, an out-of-order refund).
- A settlement CSV format reader with a normalized model and fixture.
- A metric or health signal that makes a failure mode visible before it corrupts a balance.

## Setup

```bash
python -m pip install -e ".[dev]"
PYTHONPATH=backend python -m pytest
docker compose up --build
```

## Pull requests

- One concern per pull request. State the ledger or payment behaviour that changes and how you verified it.
- `python -m pytest` must pass. PostgreSQL integration tests should pass when a database is configured; say in the PR if you could not run them.
- Schema changes need an Alembic revision and a note on migration safety.
- Do not weaken a database constraint or a signature check to make a test pass.
- If you used an AI assistant, say so and verify its output. You are responsible for the change.

## Reporting bugs

Include: the event payload (redacted), the request you made, the journal you expected, and the journal you got. For concurrency issues, include how many workers were running.

## Code of conduct

Be direct and be kind. Critique the design, not the person.
