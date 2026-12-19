import json
import os
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from decimal import Decimal
from hashlib import sha256
from uuid import uuid4

import pytest
from reconai.ledger.models import AccountType, EntrySide, LedgerTransaction
from reconai.ledger.service import create_account
from reconai.payments.models import OutboxEvent, Payment, PaymentEvent
from reconai.payments.schemas import PaymentWebhookEvent
from reconai.payments.service import ingest_event, process_next_event
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session

TEST_DATABASE_URL = os.getenv("TEST_DATABASE_URL")
pytestmark = pytest.mark.skipif(
    not TEST_DATABASE_URL,
    reason="Set TEST_DATABASE_URL to an isolated PostgreSQL test database.",
)


@pytest.fixture(scope="module")
def engine():
    assert TEST_DATABASE_URL is not None
    test_engine = create_engine(TEST_DATABASE_URL, pool_pre_ping=True)
    assert test_engine.dialect.name == "postgresql", "Integration tests require PostgreSQL."
    yield test_engine
    test_engine.dispose()


def new_account(session: Session, label: str):
    suffix = uuid4().hex
    return create_account(
        session,
        code=f"{label}-{suffix}",
        name=f"{label} payment account",
        currency="USD",
        account_type=AccountType.ASSET,
        normal_balance=EntrySide.DEBIT,
    )


def enqueue_capture(session: Session, payment_reference: str):
    payload = PaymentWebhookEvent(
        event_id=f"evt-{uuid4().hex}",
        event_type="payment.captured",
        payment_id=payment_reference,
        amount="7.25",
        payment_amount="7.25",
        currency="USD",
        occurred_at=datetime.now(UTC),
    )
    raw = json.dumps(payload.model_dump(mode="json"), separators=(",", ":")).encode()
    return ingest_event(
        session,
        provider="integration-provider",
        payload=payload,
        payload_sha256=sha256(raw).hexdigest(),
    )


def test_payment_outbox_posts_ledger_and_marks_event_in_same_transaction(engine):
    with Session(engine, expire_on_commit=False) as session:
        debit = new_account(session, "payment-debit")
        credit = new_account(session, "payment-credit")
        event, _ = enqueue_capture(session, f"payment-{uuid4().hex}")

        assert process_next_event(
            session,
            debit_account_code=debit.code,
            credit_account_code=credit.code,
        )

        persisted_event = session.get(PaymentEvent, event.id)
        outbox = session.scalar(select(OutboxEvent).where(OutboxEvent.payment_event_id == event.id))
        payment = session.get(Payment, event.payment_id)
        assert persisted_event.status == "processed"
        assert outbox.status == "processed"
        assert payment.captured_amount == Decimal("7.25")
        assert (
            session.scalar(
                select(LedgerTransaction.id).where(
                    LedgerTransaction.source_type == "payment_capture"
                )
            )
            is not None
        )


def test_concurrent_payment_workers_cannot_double_process_one_outbox_event(engine):
    with Session(engine, expire_on_commit=False) as session:
        debit = new_account(session, "payment-lock-debit")
        credit = new_account(session, "payment-lock-credit")
        provider_payment_reference = f"payment-{uuid4().hex}"
        event, _ = enqueue_capture(session, provider_payment_reference)
        event_id = event.id
        provider_event_id = event.event_id
        payment_id = event.payment_id
        debit_code, credit_code = debit.code, credit.code
    source_reference = (
        "integration-provider:"
        + sha256(
            f"integration-provider:{provider_payment_reference}:{provider_event_id}".encode()
        ).hexdigest()
    )

    def process_once(_):
        with Session(engine) as session:
            return process_next_event(
                session,
                debit_account_code=debit_code,
                credit_account_code=credit_code,
            )

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(process_once, range(2)))

    with Session(engine) as session:
        payment = session.get(Payment, payment_id)
        event = session.get(PaymentEvent, event_id)
        assert payment.captured_amount == Decimal("7.25")
        assert event.status == "processed"
        assert (
            session.scalar(
                select(LedgerTransaction.id).where(
                    LedgerTransaction.source_type == "payment_capture",
                    LedgerTransaction.source_reference == source_reference,
                )
            )
            is not None
        )
        assert sum(results) == 1
