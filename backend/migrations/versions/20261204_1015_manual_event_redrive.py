"""allow authenticated manual retries of dead-letter payment events

Revision ID: 20261204_1015
Revises: 20261202_1842
Create Date: 2026-12-04 10:15:00.000000
"""
from alembic import op
import sqlalchemy as sa


revision = "20261204_1015"
down_revision = "20261202_1842"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "outbox_events",
        sa.Column("consecutive_failures", sa.Integer(), server_default="0", nullable=False),
    )
    op.add_column(
        "outbox_events",
        sa.Column("manual_retries", sa.Integer(), server_default="0", nullable=False),
    )
    op.create_check_constraint(
        "ck_outbox_attempts_nonnegative", "outbox_events", "attempts >= 0"
    )
    op.create_check_constraint(
        "ck_outbox_consecutive_failures_nonnegative",
        "outbox_events",
        "consecutive_failures >= 0",
    )
    op.create_check_constraint(
        "ck_outbox_manual_retries_nonnegative", "outbox_events", "manual_retries >= 0"
    )


def downgrade() -> None:
    op.drop_constraint("ck_outbox_manual_retries_nonnegative", "outbox_events", type_="check")
    op.drop_constraint(
        "ck_outbox_consecutive_failures_nonnegative", "outbox_events", type_="check"
    )
    op.drop_constraint("ck_outbox_attempts_nonnegative", "outbox_events", type_="check")
    op.drop_column("outbox_events", "manual_retries")
    op.drop_column("outbox_events", "consecutive_failures")
