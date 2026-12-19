"""payment event ingestion and transactional outbox

Revision ID: 20261202_1842
Revises: 0408585027f9
Create Date: 2026-12-02 18:42:00.000000
"""

import sqlalchemy as sa
from alembic import op

revision = "20261202_1842"
down_revision = "0408585027f9"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "payments",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("provider", sa.String(length=64), nullable=False),
        sa.Column("provider_payment_id", sa.String(length=160), nullable=False),
        sa.Column("amount", sa.Numeric(precision=28, scale=8), nullable=False),
        sa.Column("currency", sa.String(length=3), nullable=False),
        sa.Column("status", sa.String(length=24), server_default="pending", nullable=False),
        sa.Column(
            "captured_amount", sa.Numeric(precision=28, scale=8), server_default="0", nullable=False
        ),
        sa.Column(
            "refunded_amount", sa.Numeric(precision=28, scale=8), server_default="0", nullable=False
        ),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.CheckConstraint("length(currency) = 3", name="ck_payments_currency_length"),
        sa.CheckConstraint("currency = upper(currency)", name="ck_payments_currency_upper"),
        sa.CheckConstraint("amount > 0", name="ck_payments_amount_positive"),
        sa.CheckConstraint("captured_amount >= 0", name="ck_payments_captured_nonnegative"),
        sa.CheckConstraint("refunded_amount >= 0", name="ck_payments_refunded_nonnegative"),
        sa.CheckConstraint(
            "refunded_amount <= captured_amount", name="ck_payments_refund_not_over_capture"
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "provider", "provider_payment_id", name="uq_payment_provider_reference"
        ),
    )
    op.create_index("ix_payments_status_created", "payments", ["status", "created_at"])
    op.create_table(
        "payment_events",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("payment_id", sa.Uuid(), nullable=False),
        sa.Column("provider", sa.String(length=64), nullable=False),
        sa.Column("event_id", sa.String(length=160), nullable=False),
        sa.Column("event_type", sa.String(length=40), nullable=False),
        sa.Column("amount", sa.Numeric(precision=28, scale=8), nullable=False),
        sa.Column("occurred_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("payload_sha256", sa.String(length=64), nullable=False),
        sa.Column("payload", sa.JSON(), nullable=False),
        sa.Column("status", sa.String(length=24), server_default="received", nullable=False),
        sa.Column("attempts", sa.Integer(), server_default="0", nullable=False),
        sa.Column("last_error", sa.String(length=500), nullable=True),
        sa.Column(
            "received_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.Column("processed_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint("amount > 0", name="ck_payment_events_amount_positive"),
        sa.ForeignKeyConstraint(["payment_id"], ["payments.id"], ondelete="RESTRICT"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("provider", "event_id", name="uq_payment_event_provider_id"),
    )
    op.create_index(
        "ix_payment_events_payment_received", "payment_events", ["payment_id", "received_at"]
    )
    op.create_table(
        "outbox_events",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("payment_event_id", sa.Uuid(), nullable=False),
        sa.Column("event_type", sa.String(length=40), nullable=False),
        sa.Column("payload", sa.JSON(), nullable=False),
        sa.Column("status", sa.String(length=24), server_default="pending", nullable=False),
        sa.Column("attempts", sa.Integer(), server_default="0", nullable=False),
        sa.Column(
            "available_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.Column("last_error", sa.String(length=500), nullable=True),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.Column("processed_at", sa.DateTime(timezone=True), nullable=True),
        sa.ForeignKeyConstraint(["payment_event_id"], ["payment_events.id"], ondelete="RESTRICT"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("payment_event_id", name="uq_outbox_payment_event"),
    )
    op.create_index("ix_outbox_ready", "outbox_events", ["status", "available_at", "created_at"])


def downgrade() -> None:
    op.drop_index("ix_outbox_ready", table_name="outbox_events")
    op.drop_table("outbox_events")
    op.drop_index("ix_payment_events_payment_received", table_name="payment_events")
    op.drop_table("payment_events")
    op.drop_index("ix_payments_status_created", table_name="payments")
    op.drop_table("payments")
