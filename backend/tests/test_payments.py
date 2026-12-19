import json
from datetime import UTC, datetime, timedelta
from hashlib import sha256

import pytest
from fastapi.testclient import TestClient
from reconai.db import get_session
from reconai.ledger.models import LedgerTransaction
from reconai.ledger.service import get_account_balance
from reconai.main import app
from reconai.payments.models import OutboxEvent, Payment, PaymentEvent
from reconai.payments.schemas import PaymentWebhookEvent
from reconai.payments.security import sha256_hmac, verify_webhook_signature
from reconai.payments.service import (
    MAX_ATTEMPTS,
    PaymentEventConflict,
    ingest_event,
    process_next_event,
    retry_dead_letter_event,
)
from sqlalchemy.orm import Session


def webhook(
    event_id="evt-1",
    event_type="payment.captured",
    amount="10.00",
    payment_amount="10.00",
    operation_id=None,
):
    return PaymentWebhookEvent.model_validate(
        {
            "event_id": event_id,
            "event_type": event_type,
            "payment_id": "pay-1",
            "amount": amount,
            "payment_amount": payment_amount,
            "currency": "USD",
            "occurred_at": "2026-12-02T10:00:00Z",
            "operation_id": operation_id,
        }
    )


def enqueue(session, payload):
    raw = json.dumps(payload.model_dump(mode="json"), separators=(",", ":")).encode()
    return ingest_event(
        session,
        provider="stripe",
        payload=payload,
        payload_sha256=sha256(raw).hexdigest(),
    )


def process(session):
    return process_next_event(
        session,
        debit_account_code="1000",
        credit_account_code="2100",
    )


def test_webhook_signature_uses_constant_time_expected_digest():
    body = b'{"event_id":"evt-1"}'
    digest = sha256_hmac(b"secret", body)
    signature = f"sha256={digest}"

    assert verify_webhook_signature("secret", signature, body)
    assert not verify_webhook_signature("secret", "sha256=wrong", body)
    assert not verify_webhook_signature("", signature, body)


@pytest.mark.parametrize("amount", ["NaN", "Infinity", "0", "1.000000001", "100000000000000000000"])
def test_webhook_rejects_non_finite_or_unrepresentable_money(amount):
    with pytest.raises(ValueError):
        webhook(amount=amount, payment_amount="99999999999999999999")


def test_signed_webhook_endpoint_rejects_bad_signature_and_deduplicates(
    session: Session, monkeypatch
):
    monkeypatch.setenv("RECONAI_WEBHOOK_SECRET", "test-secret")
    raw = json.dumps(
        {
            "event_id": "http-event-1",
            "event_type": "payment.authorized",
            "payment_id": "http-payment-1",
            "amount": "12.50",
            "payment_amount": "12.50",
            "currency": "USD",
            "occurred_at": "2026-12-02T10:00:00Z",
        },
        separators=(",", ":"),
    ).encode()
    digest = sha256_hmac(b"test-secret", raw)
    signature = f"sha256={digest}"

    def override_session():
        yield session

    app.dependency_overrides[get_session] = override_session
    try:
        with TestClient(app) as client:
            rejected = client.post(
                "/v1/webhooks/stripe",
                content=raw,
                headers={"X-ReconAI-Signature": "sha256=invalid"},
            )
            assert rejected.status_code == 401

            first = client.post(
                "/v1/webhooks/stripe",
                content=raw,
                headers={"X-ReconAI-Signature": signature},
            )
            replay = client.post(
                "/v1/webhooks/stripe",
                content=raw,
                headers={"X-ReconAI-Signature": signature},
            )
    finally:
        app.dependency_overrides.clear()

    assert first.status_code == 202
    assert first.json()["duplicate"] is False
    assert replay.status_code == 202
    assert replay.json()["duplicate"] is True


def test_ingestion_is_idempotent_and_persists_one_outbox_event(session: Session):
    payload = webhook(event_type="payment.authorized")

    first, duplicate_first = enqueue(session, payload)
    replay, duplicate_replay = enqueue(session, payload)

    assert not duplicate_first
    assert duplicate_replay
    assert replay.id == first.id
    assert session.query(Payment).count() == 1
    assert session.query(PaymentEvent).count() == 1
    assert session.query(OutboxEvent).count() == 1


def test_reused_event_id_with_changed_body_is_rejected(session: Session):
    enqueue(session, webhook(event_type="payment.authorized"))

    with pytest.raises(PaymentEventConflict):
        enqueue(session, webhook(event_type="payment.authorized", amount="9.00"))

    assert session.query(PaymentEvent).count() == 1


def test_capture_posts_balanced_journal_and_updates_payment_once(session: Session, accounts):
    cash, clearing = accounts
    event, _ = enqueue(session, webhook())

    assert process(session)
    payment = session.get(Payment, event.payment_id)
    assert payment.status == "captured"
    assert str(payment.captured_amount) == "10.00000000"
    assert get_account_balance(session, cash.id) == 10
    assert get_account_balance(session, clearing.id) == -10
    assert session.query(LedgerTransaction).count() == 1
    assert session.get(PaymentEvent, event.id).status == "processed"
    assert session.query(OutboxEvent).one().status == "processed"


def test_distinct_webhook_ids_for_same_capture_operation_do_not_double_post(
    session: Session, accounts
):
    cash, _clearing = accounts
    enqueue(session, webhook(event_id="evt-1", operation_id="capture-1"))
    enqueue(session, webhook(event_id="evt-2", operation_id="capture-1"))

    assert process(session)
    assert process(session)

    payment = session.query(Payment).one()
    assert payment.captured_amount == 10
    assert session.query(LedgerTransaction).count() == 1
    assert get_account_balance(session, cash.id) == 10


def test_capture_before_authorization_does_not_regress_payment_state(session: Session, accounts):
    enqueue(session, webhook(event_id="evt-capture", event_type="payment.captured"))
    enqueue(session, webhook(event_id="evt-auth", event_type="payment.authorized"))

    assert process(session)
    assert process(session)

    payment = session.query(Payment).one()
    assert payment.status == "captured"
    assert payment.captured_amount == 10


def test_payment_failed_after_authorization_moves_to_failed(session: Session):
    enqueue(session, webhook(event_id="evt-auth", event_type="payment.authorized"))
    enqueue(session, webhook(event_id="evt-fail", event_type="payment.failed"))

    assert process(session)
    assert process(session)

    assert session.query(Payment).one().status == "failed"


def test_refund_requires_captured_funds_and_reverses_capture(session: Session, accounts):
    cash, clearing = accounts
    enqueue(session, webhook(event_id="evt-capture", event_type="payment.captured"))
    enqueue(session, webhook(event_id="evt-refund", event_type="payment.refunded", amount="4.00"))

    assert process(session)
    assert process(session)

    payment = session.query(Payment).one()
    assert payment.status == "partially_refunded"
    assert payment.refunded_amount == 4
    assert get_account_balance(session, cash.id) == 6
    assert get_account_balance(session, clearing.id) == -6
    assert session.query(LedgerTransaction).count() == 2


def test_out_of_order_refund_is_retried_without_financial_posting(session: Session, accounts):
    event, _ = enqueue(
        session,
        webhook(event_id="evt-refund", event_type="payment.refunded", amount="4.00"),
    )

    assert process(session)

    outbox = session.query(OutboxEvent).one()
    payment = session.get(Payment, event.payment_id)
    assert outbox.status == "pending"
    assert outbox.attempts == 1
    assert outbox.last_error == "Cumulative refunds exceed captured funds."
    assert session.get(PaymentEvent, event.id).status == "retrying"
    assert payment.refunded_amount == 0
    assert session.query(LedgerTransaction).count() == 0

    session.commit()
    assert process_next_event(
        session,
        debit_account_code="1000",
        credit_account_code="2100",
        now=datetime.now(UTC) + timedelta(seconds=2),
    )
    assert session.query(OutboxEvent).one().attempts == 2


def test_dead_letter_redrive_preserves_lifetime_attempts_and_starts_new_retry_cycle(
    session: Session,
):
    event, _ = enqueue(
        session,
        webhook(event_id="evt-stuck-refund", event_type="payment.refunded", amount="4.00"),
    )
    start = datetime.now(UTC) + timedelta(seconds=2)

    for attempt in range(MAX_ATTEMPTS):
        assert process_next_event(
            session,
            debit_account_code="unused-debit",
            credit_account_code="unused-credit",
            now=start + timedelta(days=attempt),
        )
        session.commit()

    outbox = session.query(OutboxEvent).one()
    assert outbox.status == "dead_letter"
    assert outbox.attempts == MAX_ATTEMPTS
    assert outbox.consecutive_failures == MAX_ATTEMPTS

    session.commit()
    retried = retry_dead_letter_event(session, event.id)
    outbox = session.query(OutboxEvent).one()

    assert retried.status == "retrying"
    assert retried.attempts == MAX_ATTEMPTS
    assert outbox.status == "pending"
    assert outbox.attempts == MAX_ATTEMPTS
    assert outbox.consecutive_failures == 0
    assert outbox.manual_retries == 1


def test_redrive_endpoint_requires_operations_key_and_only_accepts_dead_letters(
    session: Session, monkeypatch
):
    monkeypatch.setenv("RECONAI_OPERATIONS_SECRET", "test-operations-key")
    event, _ = enqueue(session, webhook(event_type="payment.authorized"))
    outbox = session.query(OutboxEvent).one()
    event.status = "dead_letter"
    event.attempts = 8
    outbox.status = "dead_letter"
    outbox.attempts = 8
    outbox.consecutive_failures = 8
    session.commit()

    def override_session():
        with Session(session.bind, expire_on_commit=False) as request_session:
            yield request_session

    app.dependency_overrides[get_session] = override_session
    try:
        with TestClient(app) as client:
            no_key = client.post(f"/v1/payment-events/{event.id}/retry")
            wrong_key = client.post(
                f"/v1/payment-events/{event.id}/retry",
                headers={"X-ReconAI-Operations-Key": "wrong"},
            )
            accepted = client.post(
                f"/v1/payment-events/{event.id}/retry",
                headers={"X-ReconAI-Operations-Key": "test-operations-key"},
            )
            listed = client.get("/v1/payment-events")
            duplicate = client.post(
                f"/v1/payment-events/{event.id}/retry",
                headers={"X-ReconAI-Operations-Key": "test-operations-key"},
            )
    finally:
        app.dependency_overrides.clear()

    assert no_key.status_code == 401
    assert wrong_key.status_code == 401
    assert accepted.status_code == 202
    assert accepted.json()["status"] == "retrying"
    assert accepted.json()["attempts"] == 8
    assert accepted.json()["manual_retries"] == 1
    assert listed.status_code == 200
    assert listed.json()[0]["manual_retries"] == 1
    assert duplicate.status_code == 409
