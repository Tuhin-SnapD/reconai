from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from reconai.ledger.models import Account, EntrySide, LedgerTransaction
from reconai.ledger.service import (
    InvalidPosting,
    PostingLine,
    PostingRequest,
    post_transaction,
)
from reconai.metrics import outbox_metrics
from reconai.payments.models import OutboxEvent, Payment, PaymentEvent
from reconai.payments.schemas import PaymentWebhookEvent

MAX_ATTEMPTS = 8
MAX_RETRY_SECONDS = 3_600


class PaymentError(Exception):
    """Base class for payment-ingestion errors."""


class PaymentIdempotencyConflict(PaymentError):
    pass


class PaymentEventConflict(PaymentError):
    pass


class PaymentEventNotFound(PaymentError):
    pass


class PaymentEventNotDeadLetter(PaymentError):
    pass


def fingerprint_event_payload(payload: PaymentWebhookEvent) -> str:
    canonical = json.dumps(payload.model_dump(mode="json"), sort_keys=True, separators=(",", ":"))
    return sha256(canonical.encode()).hexdigest()


def ingest_event(
    session: Session,
    *,
    provider: str,
    payload: PaymentWebhookEvent,
    payload_sha256: str,
) -> tuple[PaymentEvent, bool]:
    """Persist a verified webhook and its outbox message atomically."""
    provider = provider.lower()
    received_at = datetime.now(UTC)
    try:
        with session.begin():
            existing = session.scalar(
                select(PaymentEvent).where(
                    PaymentEvent.provider == provider,
                    PaymentEvent.event_id == payload.event_id,
                )
            )
            if existing is not None:
                if existing.payload_sha256 != payload_sha256:
                    raise PaymentEventConflict(
                        "Event ID was already received with a different payload."
                    )
                return existing, True

            payment = session.scalar(
                select(Payment)
                .where(
                    Payment.provider == provider,
                    Payment.provider_payment_id == payload.payment_id,
                )
                .with_for_update()
            )
            if payment is None:
                payment = Payment(
                    provider=provider,
                    provider_payment_id=payload.payment_id,
                    amount=payload.payment_amount,
                    currency=payload.currency,
                    status="pending",
                )
                session.add(payment)
                session.flush()
            elif payment.amount != payload.payment_amount or payment.currency != payload.currency:
                raise PaymentEventConflict(
                    "Payment currency or original amount changed between events."
                )

            event = PaymentEvent(
                payment_id=payment.id,
                provider=provider,
                event_id=payload.event_id,
                event_type=payload.event_type,
                amount=payload.amount,
                occurred_at=payload.occurred_at,
                payload_sha256=payload_sha256,
                payload=payload.model_dump(mode="json"),
                received_at=received_at,
            )
            session.add(event)
            session.flush()
            session.add(
                OutboxEvent(
                    payment_event_id=event.id,
                    event_type=event.event_type,
                    payload={"payment_event_id": str(event.id)},
                    created_at=received_at,
                    available_at=received_at,
                )
            )
            session.flush()
        return event, False
    except IntegrityError:
        session.rollback()
        existing = session.scalar(
            select(PaymentEvent).where(
                PaymentEvent.provider == provider,
                PaymentEvent.event_id == payload.event_id,
            )
        )
        if existing is not None and existing.payload_sha256 == payload_sha256:
            return existing, True
        if existing is not None:
            raise PaymentEventConflict("Event ID was already received with a different payload.")
        # A concurrent first event for the same payment may have won the unique
        # provider/payment insert. Retry once against that committed payment row.
        session.rollback()
        return _retry_ingest(session, provider, payload, payload_sha256)


def _retry_ingest(
    session: Session,
    provider: str,
    payload: PaymentWebhookEvent,
    payload_sha256: str,
) -> tuple[PaymentEvent, bool]:
    try:
        with session.begin():
            payment = session.scalar(
                select(Payment)
                .where(
                    Payment.provider == provider,
                    Payment.provider_payment_id == payload.payment_id,
                )
                .with_for_update()
            )
            if payment is None:
                raise PaymentError("Payment row was not created after a concurrent webhook insert.")
            if payment.amount != payload.payment_amount or payment.currency != payload.currency:
                raise PaymentEventConflict(
                    "Payment currency or original amount changed between events."
                )
            event = PaymentEvent(
                payment_id=payment.id,
                provider=provider,
                event_id=payload.event_id,
                event_type=payload.event_type,
                amount=payload.amount,
                occurred_at=payload.occurred_at,
                payload_sha256=payload_sha256,
                payload=payload.model_dump(mode="json"),
            )
            session.add(event)
            session.flush()
            received_at = datetime.now(UTC)
            session.add(
                OutboxEvent(
                    payment_event_id=event.id,
                    event_type=event.event_type,
                    payload={"payment_event_id": str(event.id)},
                    created_at=received_at,
                    available_at=received_at,
                )
            )
            session.flush()
        return event, False
    except IntegrityError:
        session.rollback()
        existing = session.scalar(
            select(PaymentEvent).where(
                PaymentEvent.provider == provider,
                PaymentEvent.event_id == payload.event_id,
            )
        )
        if existing is not None and existing.payload_sha256 == payload_sha256:
            return existing, True
        if existing is not None:
            raise PaymentEventConflict("Event ID was already received with a different payload.")
        raise


def _posting_reference(provider: str, payment_id: str, operation_id: str) -> str:
    digest = sha256(f"{provider}:{payment_id}:{operation_id}".encode()).hexdigest()
    return f"{provider}:{digest}"


def _refresh_status(payment: Payment, event_type: str) -> None:
    if payment.refunded_amount > 0:
        payment.status = (
            "refunded"
            if payment.refunded_amount == payment.captured_amount
            else "partially_refunded"
        )
    elif payment.captured_amount > 0:
        payment.status = "captured"
    elif event_type == "payment.authorized" and payment.status == "pending":
        payment.status = "authorized"
    elif event_type == "payment.failed" and payment.status in {"pending", "authorized"}:
        payment.status = "failed"
    elif event_type == "payment.cancelled" and payment.status in {"pending", "authorized"}:
        payment.status = "cancelled"


def _post_money_event(
    session: Session,
    *,
    event: PaymentEvent,
    payment: Payment,
    debit_account_code: str,
    credit_account_code: str,
) -> bool:
    debit_account = session.scalar(
        select(Account).where(Account.code == debit_account_code).with_for_update()
    )
    credit_account = session.scalar(
        select(Account).where(Account.code == credit_account_code).with_for_update()
    )
    if debit_account is None or credit_account is None:
        raise InvalidPosting("Configured payment posting accounts do not exist.")
    if debit_account.currency != payment.currency or credit_account.currency != payment.currency:
        raise InvalidPosting("Configured payment posting accounts must match the payment currency.")
    if event.event_type == "payment.captured":
        lines = (
            PostingLine(debit_account.id, EntrySide.DEBIT, event.amount, "Payment capture"),
            PostingLine(credit_account.id, EntrySide.CREDIT, event.amount, "Payment capture"),
        )
        label = "capture"
    else:
        lines = (
            PostingLine(debit_account.id, EntrySide.CREDIT, event.amount, "Payment refund"),
            PostingLine(credit_account.id, EntrySide.DEBIT, event.amount, "Payment refund"),
        )
        label = "refund"
    operation_id = str(event.payload.get("operation_id") or event.event_id)
    source_type = f"payment_{label}"
    source_reference = _posting_reference(
        payment.provider, payment.provider_payment_id, operation_id
    )
    existed = (
        session.scalar(
            select(LedgerTransaction.id).where(
                LedgerTransaction.source_type == source_type,
                LedgerTransaction.source_reference == source_reference,
            )
        )
        is not None
    )
    post_transaction(
        session,
        PostingRequest(
            currency=payment.currency,
            description=f"Payment {label}: {payment.provider_payment_id}"[:500],
            source_type=source_type,
            source_reference=source_reference,
            lines=lines,
        ),
    )
    return not existed


def process_next_event(
    session: Session,
    *,
    debit_account_code: str,
    credit_account_code: str,
    now: datetime | None = None,
) -> bool:
    """Process one outbox event atomically; safe for concurrent at-least-once workers."""
    now = now or datetime.now(UTC)
    outbox_id: UUID | None = None
    try:
        with session.begin():
            outbox = session.scalar(
                select(OutboxEvent)
                .where(
                    OutboxEvent.status == "pending",
                    OutboxEvent.available_at <= now,
                )
                .order_by(OutboxEvent.created_at, OutboxEvent.id)
                .with_for_update(skip_locked=True)
                .limit(1)
            )
            if outbox is None:
                return False
            outbox_id = outbox.id
            event_id = UUID(outbox.payload["payment_event_id"])
            event = session.scalar(
                select(PaymentEvent).where(PaymentEvent.id == event_id).with_for_update()
            )
            if event is None:
                raise PaymentError("Outbox references a missing payment event.")
            payment = session.scalar(
                select(Payment).where(Payment.id == event.payment_id).with_for_update()
            )
            if payment is None:
                raise PaymentError("Payment event references a missing payment.")

            if event.event_type == "payment.captured":
                if payment.captured_amount + event.amount > payment.amount:
                    raise PaymentError("Cumulative captures exceed the original payment amount.")
                is_new_operation = _post_money_event(
                    session,
                    event=event,
                    payment=payment,
                    debit_account_code=debit_account_code,
                    credit_account_code=credit_account_code,
                )
                if is_new_operation:
                    payment.captured_amount += event.amount
            elif event.event_type == "payment.refunded":
                if payment.refunded_amount + event.amount > payment.captured_amount:
                    raise PaymentError("Cumulative refunds exceed captured funds.")
                is_new_operation = _post_money_event(
                    session,
                    event=event,
                    payment=payment,
                    debit_account_code=debit_account_code,
                    credit_account_code=credit_account_code,
                )
                if is_new_operation:
                    payment.refunded_amount += event.amount

            _refresh_status(payment, event.event_type)
            event.status = "processed"
            event.attempts += 1
            event.last_error = None
            event.processed_at = now
            outbox.status = "processed"
            outbox.attempts += 1
            outbox.consecutive_failures = 0
            outbox.last_error = None
            outbox.processed_at = now
        outbox_metrics.inc_processed()
        return True
    except Exception as exc:
        session.rollback()
        if outbox_id is None:
            # A selection failure does not identify a row to reschedule.
            raise
        with session.begin():
            outbox = session.scalar(
                select(OutboxEvent).where(OutboxEvent.id == outbox_id).with_for_update()
            )
            if outbox is None or outbox.status != "pending":
                return True
            event = session.scalar(
                select(PaymentEvent).where(PaymentEvent.id == outbox.payment_event_id)
            )
            attempts = outbox.attempts + 1
            consecutive_failures = outbox.consecutive_failures + 1
            outbox.attempts = attempts
            outbox.consecutive_failures = consecutive_failures
            message = str(exc)[:500]
            outbox.last_error = message
            if event is not None:
                event.attempts = attempts
                event.last_error = message
            if consecutive_failures >= MAX_ATTEMPTS:
                outbox.status = "dead_letter"
                if event is not None:
                    event.status = "dead_letter"
                dead_lettered = True
            else:
                delay = min(2 ** (consecutive_failures - 1), MAX_RETRY_SECONDS)
                outbox.available_at = now + timedelta(seconds=delay)
                if event is not None:
                    event.status = "retrying"
                dead_lettered = False
        if dead_lettered:
            outbox_metrics.inc_dead_lettered()
        else:
            outbox_metrics.inc_retried()
        return True


def retry_dead_letter_event(session: Session, event_id: UUID) -> PaymentEvent:
    """Requeue one dead-letter event without losing its lifetime attempt history."""
    with session.begin():
        # Lock in the same order as the worker to avoid a worker/operator deadlock.
        outbox = session.scalar(
            select(OutboxEvent).where(OutboxEvent.payment_event_id == event_id).with_for_update()
        )
        event = session.scalar(
            select(PaymentEvent).where(PaymentEvent.id == event_id).with_for_update()
        )
        if event is None:
            raise PaymentEventNotFound(f"Unknown payment event: {event_id}")
        if outbox is None or outbox.status != "dead_letter":
            raise PaymentEventNotDeadLetter("Only dead-lettered payment events can be retried.")
        now = datetime.now(UTC)
        outbox.status = "pending"
        outbox.available_at = now
        outbox.consecutive_failures = 0
        outbox.manual_retries += 1
        outbox.processed_at = None
        event.status = "retrying"
        event.processed_at = None
    outbox_metrics.inc_redriven()
    return event
