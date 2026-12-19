from __future__ import annotations

from dataclasses import dataclass
from threading import Lock

from sqlalchemy import case, func, select
from sqlalchemy.orm import Session

from reconai.payments.models import OutboxEvent

PROMETHEUS_CONTENT_TYPE = "text/plain; version=0.0.4; charset=utf-8"


@dataclass(frozen=True)
class OutboxMetricsSnapshot:
    processed_total: int
    retried_total: int
    dead_lettered_total: int
    redriven_total: int
    backlog: int


class OutboxMetrics:
    """Thread-safe in-process registry for outbox worker counters and backlog gauge."""

    def __init__(self) -> None:
        self._lock = Lock()
        self._processed_total = 0
        self._retried_total = 0
        self._dead_lettered_total = 0
        self._redriven_total = 0
        self._backlog = 0

    def inc_processed(self, amount: int = 1) -> None:
        with self._lock:
            self._processed_total += amount

    def inc_retried(self, amount: int = 1) -> None:
        with self._lock:
            self._retried_total += amount

    def inc_dead_lettered(self, amount: int = 1) -> None:
        with self._lock:
            self._dead_lettered_total += amount

    def inc_redriven(self, amount: int = 1) -> None:
        with self._lock:
            self._redriven_total += amount

    def set_backlog(self, value: int) -> None:
        with self._lock:
            self._backlog = max(0, value)

    def reset(self) -> None:
        with self._lock:
            self._processed_total = 0
            self._retried_total = 0
            self._dead_lettered_total = 0
            self._redriven_total = 0
            self._backlog = 0

    def snapshot(self) -> OutboxMetricsSnapshot:
        with self._lock:
            return OutboxMetricsSnapshot(
                processed_total=self._processed_total,
                retried_total=self._retried_total,
                dead_lettered_total=self._dead_lettered_total,
                redriven_total=self._redriven_total,
                backlog=self._backlog,
            )

    def render(self) -> str:
        return render_prometheus(self.snapshot())


outbox_metrics = OutboxMetrics()


def count_outbox_backlog(session: Session) -> int:
    """Return the current number of pending outbox events."""
    stmt = select(func.count(OutboxEvent.id)).where(OutboxEvent.status == "pending")
    if session.in_transaction():
        count = session.scalar(stmt)
    else:
        with session.begin():
            count = session.scalar(stmt)
    return int(count or 0)


def collect_outbox_metrics(session: Session) -> OutboxMetricsSnapshot:
    """Collect authoritative outbox metrics from the shared database.

    Reading from `outbox_events` ensures `GET /metrics` on the API container
    reflects work performed by separate `payment-worker` containers.
    """
    retry_expr = case(
        (
            OutboxEvent.status.in_(("processed", "dead_letter")),
            OutboxEvent.attempts - 1 - OutboxEvent.manual_retries,
        ),
        else_=OutboxEvent.attempts - OutboxEvent.manual_retries,
    )
    clamped_retry_expr = case((retry_expr > 0, retry_expr), else_=0)

    stmt = select(
        func.coalesce(
            func.sum(case((OutboxEvent.status == "processed", 1), else_=0)), 0
        ).label("processed_total"),
        func.coalesce(func.sum(clamped_retry_expr), 0).label("retried_total"),
        func.coalesce(
            func.sum(
                case((OutboxEvent.status == "dead_letter", 1), else_=0)
                + OutboxEvent.manual_retries
            ),
            0,
        ).label("dead_lettered_total"),
        func.coalesce(func.sum(OutboxEvent.manual_retries), 0).label("redriven_total"),
        func.coalesce(
            func.sum(case((OutboxEvent.status == "pending", 1), else_=0)), 0
        ).label("backlog"),
    )
    if session.in_transaction():
        row = session.execute(stmt).one()
    else:
        with session.begin():
            row = session.execute(stmt).one()

    return OutboxMetricsSnapshot(
        processed_total=int(row.processed_total),
        retried_total=int(row.retried_total),
        dead_lettered_total=int(row.dead_lettered_total),
        redriven_total=int(row.redriven_total),
        backlog=int(row.backlog),
    )


def render_prometheus(snapshot: OutboxMetricsSnapshot) -> str:
    """Render an outbox metrics snapshot in Prometheus text exposition format."""
    lines = [
        "# HELP reconai_outbox_events_processed_total Total outbox events processed successfully.",
        "# TYPE reconai_outbox_events_processed_total counter",
        f"reconai_outbox_events_processed_total {snapshot.processed_total}",
        "# HELP reconai_outbox_events_retried_total Total automatic outbox event retries scheduled.",
        "# TYPE reconai_outbox_events_retried_total counter",
        f"reconai_outbox_events_retried_total {snapshot.retried_total}",
        "# HELP reconai_outbox_events_dead_lettered_total Total outbox events moved to dead-letter.",
        "# TYPE reconai_outbox_events_dead_lettered_total counter",
        f"reconai_outbox_events_dead_lettered_total {snapshot.dead_lettered_total}",
        "# HELP reconai_outbox_events_redriven_total Total dead-lettered outbox events manually redriven.",
        "# TYPE reconai_outbox_events_redriven_total counter",
        f"reconai_outbox_events_redriven_total {snapshot.redriven_total}",
        "# HELP reconai_outbox_backlog Current number of pending events waiting in the outbox.",
        "# TYPE reconai_outbox_backlog gauge",
        f"reconai_outbox_backlog {snapshot.backlog}",
    ]
    return "\n".join(lines) + "\n"
