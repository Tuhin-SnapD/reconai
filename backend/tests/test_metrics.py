import json
from datetime import UTC, datetime, timedelta
from hashlib import sha256

from fastapi.testclient import TestClient
from reconai.db import get_session
from reconai.main import app
from reconai.metrics import PROMETHEUS_CONTENT_TYPE, outbox_metrics
from reconai.payments.schemas import PaymentWebhookEvent
from reconai.payments.service import (
    MAX_ATTEMPTS,
    ingest_event,
    process_next_event,
    retry_dead_letter_event,
)
from reconai.worker import poll_once
from sqlalchemy.orm import Session


def _enqueue(session: Session, *, event_id: str, payment_id: str = "pay-metrics-1"):
    payload = PaymentWebhookEvent.model_validate(
        {
            "event_id": event_id,
            "event_type": "payment.captured",
            "payment_id": payment_id,
            "amount": "25.00",
            "payment_amount": "25.00",
            "currency": "USD",
            "occurred_at": "2026-12-02T10:00:00Z",
        }
    )
    raw = json.dumps(payload.model_dump(mode="json"), separators=(",", ":")).encode()
    return ingest_event(
        session,
        provider="stripe",
        payload=payload,
        payload_sha256=sha256(raw).hexdigest(),
    )


def _parse_prometheus(body: str) -> dict[str, int]:
    values: dict[str, int] = {}
    for line in body.splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        name, raw_value = line.split()
        values[name] = int(raw_value)
    return values


def _scrape_metrics(session: Session) -> tuple[str, dict[str, int]]:
    def override_session():
        yield session

    app.dependency_overrides[get_session] = override_session
    try:
        with TestClient(app) as client:
            response = client.get("/metrics")
    finally:
        app.dependency_overrides.clear()

    assert response.status_code == 200
    assert response.headers["content-type"] == PROMETHEUS_CONTENT_TYPE
    return response.text, _parse_prometheus(response.text)


def test_metrics_endpoint_tracks_processed_event_and_backlog(session: Session, accounts):
    outbox_metrics.reset()

    body, initial = _scrape_metrics(session)
    assert "# TYPE reconai_outbox_events_processed_total counter" in body
    assert "# TYPE reconai_outbox_backlog gauge" in body
    assert initial == {
        "reconai_outbox_events_processed_total": 0,
        "reconai_outbox_events_retried_total": 0,
        "reconai_outbox_events_dead_lettered_total": 0,
        "reconai_outbox_events_redriven_total": 0,
        "reconai_outbox_backlog": 0,
    }

    _enqueue(session, event_id="evt-ok-1")
    _, pending = _scrape_metrics(session)
    assert pending["reconai_outbox_backlog"] == 1
    assert pending["reconai_outbox_events_processed_total"] == 0

    worked = poll_once(session, debit_account_code="1000", credit_account_code="2100")
    assert worked is True

    _, after = _scrape_metrics(session)
    assert after == {
        "reconai_outbox_events_processed_total": 1,
        "reconai_outbox_events_retried_total": 0,
        "reconai_outbox_events_dead_lettered_total": 0,
        "reconai_outbox_events_redriven_total": 0,
        "reconai_outbox_backlog": 0,
    }
    snap = outbox_metrics.snapshot()
    assert snap.processed_total == 1
    assert snap.backlog == 0


def test_metrics_endpoint_tracks_retries_dead_letters_and_manual_redrive(
    session: Session, accounts
):
    outbox_metrics.reset()
    event, _ = _enqueue(session, event_id="evt-fail-1", payment_id="pay-fail-1")

    now = datetime.now(UTC)
    for attempt in range(MAX_ATTEMPTS):
        assert process_next_event(
            session,
            debit_account_code="9999",
            credit_account_code="2100",
            now=now,
        )
        now += timedelta(hours=2)

    _, dead_lettered = _scrape_metrics(session)
    assert dead_lettered == {
        "reconai_outbox_events_processed_total": 0,
        "reconai_outbox_events_retried_total": MAX_ATTEMPTS - 1,
        "reconai_outbox_events_dead_lettered_total": 1,
        "reconai_outbox_events_redriven_total": 0,
        "reconai_outbox_backlog": 0,
    }
    worker_snap = outbox_metrics.snapshot()
    assert worker_snap.retried_total == MAX_ATTEMPTS - 1
    assert worker_snap.dead_lettered_total == 1

    retry_dead_letter_event(session, event.id)
    _, redriven = _scrape_metrics(session)
    assert redriven["reconai_outbox_events_redriven_total"] == 1
    assert redriven["reconai_outbox_events_dead_lettered_total"] == 1
    assert redriven["reconai_outbox_events_retried_total"] == MAX_ATTEMPTS - 1
    assert redriven["reconai_outbox_backlog"] == 1

    assert poll_once(session, debit_account_code="1000", credit_account_code="2100")
    _, recovered = _scrape_metrics(session)
    assert recovered == {
        "reconai_outbox_events_processed_total": 1,
        "reconai_outbox_events_retried_total": MAX_ATTEMPTS - 1,
        "reconai_outbox_events_dead_lettered_total": 1,
        "reconai_outbox_events_redriven_total": 1,
        "reconai_outbox_backlog": 0,
    }
    assert outbox_metrics.snapshot().redriven_total == 1
    assert outbox_metrics.snapshot().processed_total == 1
    assert outbox_metrics.snapshot().backlog == 0
