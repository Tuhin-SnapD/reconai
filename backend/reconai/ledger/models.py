from datetime import UTC, datetime
from decimal import Decimal
from enum import StrEnum
from uuid import UUID, uuid4

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    Enum,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Numeric,
    String,
    UniqueConstraint,
    Uuid,
    func,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from reconai.db import Base


class AccountType(StrEnum):
    ASSET = "asset"
    LIABILITY = "liability"
    EQUITY = "equity"
    REVENUE = "revenue"
    EXPENSE = "expense"
    CLEARING = "clearing"


class EntrySide(StrEnum):
    DEBIT = "debit"
    CREDIT = "credit"


class TransactionStatus(StrEnum):
    DRAFT = "draft"
    POSTED = "posted"


class Account(Base):
    __tablename__ = "accounts"
    __table_args__ = (
        UniqueConstraint("id", "currency", name="uq_accounts_id_currency"),
        CheckConstraint("length(currency) = 3", name="ck_accounts_currency_length"),
        CheckConstraint("currency = upper(currency)", name="ck_accounts_currency_upper"),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid4)
    code: Mapped[str] = mapped_column(String(64), unique=True, nullable=False)
    name: Mapped[str] = mapped_column(String(160), nullable=False)
    currency: Mapped[str] = mapped_column(String(3), nullable=False)
    account_type: Mapped[AccountType] = mapped_column(
        Enum(
            AccountType,
            native_enum=False,
            length=16,
            values_callable=lambda enum: [member.value for member in enum],
        ),
        nullable=False,
    )
    normal_balance: Mapped[EntrySide] = mapped_column(
        Enum(
            EntrySide,
            native_enum=False,
            length=8,
            values_callable=lambda enum: [member.value for member in enum],
        ),
        nullable=False,
    )
    is_active: Mapped[bool] = mapped_column(default=True, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )

    balance_snapshot: Mapped["AccountBalanceSnapshot"] = relationship(
        back_populates="account", cascade="all, delete-orphan", uselist=False
    )


class LedgerTransaction(Base):
    __tablename__ = "ledger_transactions"
    __table_args__ = (
        UniqueConstraint("id", "currency", name="uq_ledger_transactions_id_currency"),
        UniqueConstraint(
            "source_type", "source_reference", name="uq_ledger_source_reference"
        ),
        UniqueConstraint("reversal_of_id", name="uq_ledger_reversal_of"),
        CheckConstraint("length(currency) = 3", name="ck_ledger_currency_length"),
        CheckConstraint("currency = upper(currency)", name="ck_ledger_currency_upper"),
        CheckConstraint(
            "(source_type IS NULL) = (source_reference IS NULL)",
            name="ck_ledger_source_pair",
        ),
        ForeignKeyConstraint(
            ["reversal_of_id", "currency"],
            ["ledger_transactions.id", "ledger_transactions.currency"],
            ondelete="RESTRICT",
            name="fk_ledger_reversal_currency",
        ),
        CheckConstraint(
            "(status = 'posted' AND posted_at IS NOT NULL) OR "
            "(status = 'draft' AND posted_at IS NULL)",
            name="ck_ledger_posted_timestamp",
        ),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid4)
    currency: Mapped[str] = mapped_column(String(3), nullable=False)
    status: Mapped[TransactionStatus] = mapped_column(
        Enum(
            TransactionStatus,
            native_enum=False,
            length=8,
            values_callable=lambda enum: [member.value for member in enum],
        ),
        default=TransactionStatus.DRAFT,
        nullable=False,
    )
    description: Mapped[str] = mapped_column(String(500), nullable=False)
    source_type: Mapped[str | None] = mapped_column(String(64))
    source_reference: Mapped[str | None] = mapped_column(String(160))
    request_fingerprint: Mapped[str | None] = mapped_column(String(64))
    reversal_of_id: Mapped[UUID | None] = mapped_column(Uuid(as_uuid=True))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    posted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    entries: Mapped[list["LedgerEntry"]] = relationship(
        back_populates="transaction",
        cascade="all, delete-orphan",
        order_by="LedgerEntry.line_number",
    )


class LedgerEntry(Base):
    __tablename__ = "ledger_entries"
    __table_args__ = (
        ForeignKeyConstraint(
            ["transaction_id", "currency"],
            ["ledger_transactions.id", "ledger_transactions.currency"],
            ondelete="RESTRICT",
            name="fk_entries_transaction_currency",
        ),
        ForeignKeyConstraint(
            ["account_id", "currency"],
            ["accounts.id", "accounts.currency"],
            ondelete="RESTRICT",
            name="fk_entries_account_currency",
        ),
        CheckConstraint("amount > 0", name="ck_ledger_entries_positive_amount"),
        CheckConstraint("line_number > 0", name="ck_ledger_entries_line_number"),
        UniqueConstraint(
            "transaction_id", "line_number", name="uq_ledger_entry_transaction_line"
        ),
        Index("ix_ledger_entries_account_created", "account_id", "created_at"),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid4)
    transaction_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    account_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    currency: Mapped[str] = mapped_column(String(3), nullable=False)
    line_number: Mapped[int] = mapped_column(nullable=False)
    side: Mapped[EntrySide] = mapped_column(
        Enum(
            EntrySide,
            native_enum=False,
            length=8,
            values_callable=lambda enum: [member.value for member in enum],
        ),
        nullable=False,
    )
    amount: Mapped[Decimal] = mapped_column(Numeric(28, 8, asdecimal=True), nullable=False)
    memo: Mapped[str | None] = mapped_column(String(250))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )

    transaction: Mapped[LedgerTransaction] = relationship(back_populates="entries")


class AccountBalanceSnapshot(Base):
    __tablename__ = "account_balance_snapshots"
    __table_args__ = (
        CheckConstraint("total_debits >= 0", name="ck_balance_snapshot_debits_nonnegative"),
        CheckConstraint("total_credits >= 0", name="ck_balance_snapshot_credits_nonnegative"),
        CheckConstraint("entry_count >= 0", name="ck_balance_snapshot_entry_count_nonnegative"),
    )

    account_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("accounts.id", ondelete="RESTRICT"), primary_key=True
    )
    total_debits: Mapped[Decimal] = mapped_column(
        Numeric(28, 8, asdecimal=True), default=Decimal("0"), nullable=False
    )
    total_credits: Mapped[Decimal] = mapped_column(
        Numeric(28, 8, asdecimal=True), default=Decimal("0"), nullable=False
    )
    entry_count: Mapped[int] = mapped_column(default=0, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=lambda: datetime.now(UTC), nullable=False
    )

    account: Mapped[Account] = relationship(back_populates="balance_snapshot")
