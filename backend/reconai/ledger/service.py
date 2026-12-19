from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation, localcontext
from uuid import UUID

from sqlalchemy import func, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, selectinload

from reconai.ledger.models import (
    Account,
    AccountBalanceSnapshot,
    AccountType,
    EntrySide,
    LedgerEntry,
    LedgerTransaction,
    TransactionStatus,
)

MAX_SCALE = 8
MAX_TRANSACTION_LINES = 1_000


class LedgerError(Exception):
    """Base exception for ledger domain errors."""


class InvalidPosting(LedgerError):
    pass


class IdempotencyConflict(LedgerError):
    pass


class AccountNotFound(LedgerError):
    pass


class TransactionNotFound(LedgerError):
    pass


@dataclass(frozen=True, slots=True)
class PostingLine:
    account_id: UUID
    side: EntrySide
    amount: Decimal
    memo: str | None = None


@dataclass(frozen=True, slots=True)
class PostingRequest:
    currency: str
    description: str
    lines: tuple[PostingLine, ...]
    source_type: str | None = None
    source_reference: str | None = None
    reversal_of_id: UUID | None = None


def _validated_amount(amount: Decimal) -> Decimal:
    if isinstance(amount, float):
        raise InvalidPosting("Monetary amounts must be Decimal values, not floats.")
    try:
        value = amount if isinstance(amount, Decimal) else Decimal(amount)
    except (InvalidOperation, TypeError, ValueError) as exc:
        raise InvalidPosting("Amount is not a valid decimal value.") from exc
    if not value.is_finite() or value <= 0:
        raise InvalidPosting("Every ledger entry amount must be finite and greater than zero.")
    if max(0, -value.as_tuple().exponent) > MAX_SCALE:
        raise InvalidPosting(f"Amount scale cannot exceed {MAX_SCALE} decimal places.")
    integer_digits = max(0, len(value.as_tuple().digits) + value.as_tuple().exponent)
    if integer_digits > 20:
        raise InvalidPosting("Amount exceeds the ledger's 20-digit integral precision.")
    return value


def _prepare_request(request: PostingRequest) -> tuple[str, tuple[PostingLine, ...], str]:
    currency = request.currency.upper()
    if len(currency) != 3 or not currency.isascii() or not currency.isalpha():
        raise InvalidPosting("Currency must be a three-letter ISO currency code.")
    if not request.description.strip():
        raise InvalidPosting("Description is required.")
    if len(request.description.strip()) > 500:
        raise InvalidPosting("Description cannot exceed 500 characters.")
    if len(request.lines) < 2:
        raise InvalidPosting("A posted transaction requires at least two entries.")
    if len(request.lines) > MAX_TRANSACTION_LINES:
        raise InvalidPosting(
            f"A transaction cannot contain more than {MAX_TRANSACTION_LINES} entries."
        )
    if (request.source_type is None) != (request.source_reference is None):
        raise InvalidPosting("source_type and source_reference must be provided together.")
    if request.source_type is not None and (
        not request.source_type.strip() or not request.source_reference.strip()
    ):
        raise InvalidPosting("Source identifiers cannot be empty.")
    if request.source_type is not None and len(request.source_type) > 64:
        raise InvalidPosting("source_type cannot exceed 64 characters.")
    if request.source_reference is not None and len(request.source_reference) > 160:
        raise InvalidPosting("source_reference cannot exceed 160 characters.")
    if any(line.memo is not None and len(line.memo) > 250 for line in request.lines):
        raise InvalidPosting("Entry memo cannot exceed 250 characters.")

    try:
        lines = tuple(
            PostingLine(
                account_id=line.account_id,
                side=EntrySide(line.side),
                amount=_validated_amount(line.amount),
                memo=line.memo,
            )
            for line in request.lines
        )
    except ValueError as exc:
        raise InvalidPosting("Entry side must be debit or credit.") from exc
    with localcontext() as decimal_context:
        decimal_context.prec = 40
        debits = sum((line.amount for line in lines if line.side is EntrySide.DEBIT), Decimal(0))
        credits = sum((line.amount for line in lines if line.side is EntrySide.CREDIT), Decimal(0))
    if debits != credits:
        raise InvalidPosting("Ledger transaction is not balanced: debits must equal credits.")

    fingerprint_lines = sorted(
        (
            str(line.account_id),
            line.side.value,
            format(line.amount.normalize(), "f"),
            line.memo,
        )
        for line in lines
    )
    fingerprint_data = {
        "currency": currency,
        "description": request.description.strip(),
        "reversal_of_id": str(request.reversal_of_id) if request.reversal_of_id else None,
        "lines": fingerprint_lines,
    }
    fingerprint = hashlib.sha256(
        json.dumps(fingerprint_data, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()
    return currency, lines, fingerprint


def create_account(
    session: Session,
    *,
    code: str,
    name: str,
    currency: str,
    account_type: AccountType,
    normal_balance: EntrySide | None = None,
) -> Account:
    currency = currency.upper()
    if len(currency) != 3 or not currency.isascii() or not currency.isalpha():
        raise InvalidPosting("Currency must be a three-letter ISO currency code.")
    if not code.strip() or not name.strip():
        raise InvalidPosting("Account code and name are required.")
    if len(code.strip()) > 64 or len(name.strip()) > 160:
        raise InvalidPosting("Account code or name exceeds its maximum length.")
    if normal_balance is None:
        try:
            account_type = AccountType(account_type)
        except ValueError as exc:
            raise InvalidPosting("Account type is invalid.") from exc
        normal_balance = (
            EntrySide.DEBIT
            if account_type
            in {
                AccountType.ASSET,
                AccountType.EXPENSE,
            }
            else EntrySide.CREDIT
        )
    else:
        try:
            account_type = AccountType(account_type)
            normal_balance = EntrySide(normal_balance)
        except ValueError as exc:
            raise InvalidPosting("Account type or normal balance is invalid.") from exc
    with session.begin():
        account = Account(
            code=code.strip(),
            name=name.strip(),
            currency=currency,
            account_type=AccountType(account_type),
            normal_balance=EntrySide(normal_balance),
        )
        account.balance_snapshot = AccountBalanceSnapshot()
        session.add(account)
        session.flush()
    return account


def _existing_posting(
    session: Session,
    request: PostingRequest,
    fingerprint: str,
) -> LedgerTransaction | None:
    if request.source_type is not None:
        existing = session.scalar(
            select(LedgerTransaction).where(
                LedgerTransaction.source_type == request.source_type,
                LedgerTransaction.source_reference == request.source_reference,
            )
        )
    elif request.reversal_of_id is not None:
        existing = session.scalar(
            select(LedgerTransaction).where(
                LedgerTransaction.reversal_of_id == request.reversal_of_id
            )
        )
    else:
        return None
    if existing is not None and (
        existing.request_fingerprint != fingerprint
        or existing.source_type != request.source_type
        or existing.source_reference != request.source_reference
    ):
        raise IdempotencyConflict(
            "Source reference already exists with a different posting payload."
        )
    return existing


def post_transaction(session: Session, request: PostingRequest) -> LedgerTransaction:
    """Atomically post a balanced journal, owning the supplied session transaction."""
    currency, lines, fingerprint = _prepare_request(request)
    try:
        transaction_scope = session.begin_nested() if session.in_transaction() else session.begin()
        with transaction_scope:
            existing = _existing_posting(session, request, fingerprint)
            if existing is not None:
                return existing

            account_ids = sorted({line.account_id for line in lines}, key=str)
            accounts = session.scalars(
                select(Account)
                .where(Account.id.in_(account_ids))
                .order_by(Account.id)
                .with_for_update()
            ).all()
            accounts_by_id = {account.id: account for account in accounts}
            missing = set(account_ids) - set(accounts_by_id)
            if missing:
                raise AccountNotFound(
                    f"Unknown account(s): {', '.join(map(str, sorted(missing, key=str)))}"
                )
            if any(not account.is_active for account in accounts):
                raise InvalidPosting("Cannot post to an inactive account.")
            if any(account.currency != currency for account in accounts):
                raise InvalidPosting("All posting accounts must use the transaction currency.")

            transaction = LedgerTransaction(
                currency=currency,
                status=TransactionStatus.DRAFT,
                description=request.description.strip(),
                source_type=request.source_type,
                source_reference=request.source_reference,
                request_fingerprint=fingerprint if request.source_type is not None else None,
                reversal_of_id=request.reversal_of_id,
                posted_at=None,
            )
            for index, line in enumerate(lines, start=1):
                transaction.entries.append(
                    LedgerEntry(
                        account_id=line.account_id,
                        currency=currency,
                        line_number=index,
                        side=line.side,
                        amount=line.amount,
                        memo=line.memo,
                    )
                )
            session.add(transaction)
            session.flush()

            transaction.status = TransactionStatus.POSTED
            transaction.posted_at = datetime.now(UTC)
            session.flush()

            totals: dict[UUID, list[Decimal | int]] = {}
            for line in lines:
                bucket = totals.setdefault(line.account_id, [Decimal(0), Decimal(0), 0])
                bucket[0 if line.side is EntrySide.DEBIT else 1] += line.amount
                bucket[2] += 1
            for account_id, (debits, credits, count) in totals.items():
                result = session.execute(
                    update(AccountBalanceSnapshot)
                    .where(AccountBalanceSnapshot.account_id == account_id)
                    .values(
                        total_debits=AccountBalanceSnapshot.total_debits + debits,
                        total_credits=AccountBalanceSnapshot.total_credits + credits,
                        entry_count=AccountBalanceSnapshot.entry_count + count,
                        updated_at=datetime.now(UTC),
                    )
                )
                if result.rowcount != 1:
                    raise LedgerError(f"Balance snapshot missing for account {account_id}.")
        return transaction
    except IntegrityError:
        session.rollback()
        existing = _existing_posting(session, request, fingerprint)
        if existing is not None:
            return existing
        if request.reversal_of_id is not None:
            reversal = session.scalar(
                select(LedgerTransaction).where(
                    LedgerTransaction.reversal_of_id == request.reversal_of_id
                )
            )
            if reversal is not None:
                if (
                    reversal.request_fingerprint == fingerprint
                    and reversal.source_type == request.source_type
                    and reversal.source_reference == request.source_reference
                ):
                    return reversal
                raise IdempotencyConflict(
                    "This ledger transaction already has a different compensating reversal."
                )
        raise


def get_account_balance(session: Session, account_id: UUID) -> Decimal:
    row = session.execute(
        select(Account, AccountBalanceSnapshot)
        .join(AccountBalanceSnapshot, AccountBalanceSnapshot.account_id == Account.id)
        .where(Account.id == account_id)
    ).one_or_none()
    if row is None:
        raise AccountNotFound(f"Unknown account: {account_id}")
    account, snapshot = row
    if account.normal_balance is EntrySide.DEBIT:
        return snapshot.total_debits - snapshot.total_credits
    return snapshot.total_credits - snapshot.total_debits


def rebuild_balance_snapshot(session: Session, account_id: UUID) -> AccountBalanceSnapshot:
    """Recompute one balance projection from immutable posted ledger entries."""
    with session.begin():
        account = session.scalar(select(Account).where(Account.id == account_id).with_for_update())
        if account is None:
            raise AccountNotFound(f"Unknown account: {account_id}")

        debit_total, credit_total, entry_count = session.execute(
            select(
                func.coalesce(
                    func.sum(LedgerEntry.amount).filter(LedgerEntry.side == EntrySide.DEBIT), 0
                ),
                func.coalesce(
                    func.sum(LedgerEntry.amount).filter(LedgerEntry.side == EntrySide.CREDIT), 0
                ),
                func.count(LedgerEntry.id),
            )
            .join(LedgerTransaction, LedgerTransaction.id == LedgerEntry.transaction_id)
            .where(
                LedgerEntry.account_id == account_id,
                LedgerTransaction.status == TransactionStatus.POSTED,
            )
        ).one()
        snapshot = session.get(AccountBalanceSnapshot, account_id)
        if snapshot is None:
            raise LedgerError(f"Balance snapshot missing for account {account_id}.")
        snapshot.total_debits = debit_total
        snapshot.total_credits = credit_total
        snapshot.entry_count = entry_count
        snapshot.updated_at = datetime.now(UTC)
        session.flush()
    return snapshot


def reverse_transaction(
    session: Session,
    *,
    transaction_id: UUID,
    source_type: str,
    source_reference: str,
    description: str,
) -> LedgerTransaction:
    """Post one immutable compensating journal for an existing posted transaction."""
    original = session.scalar(
        select(LedgerTransaction)
        .options(selectinload(LedgerTransaction.entries))
        .where(LedgerTransaction.id == transaction_id)
    )
    if original is None:
        session.rollback()
        raise TransactionNotFound(f"Unknown ledger transaction: {transaction_id}")
    if original.status is not TransactionStatus.POSTED:
        session.rollback()
        raise InvalidPosting("Only posted transactions can be reversed.")
    if not original.entries:
        session.rollback()
        raise InvalidPosting("Cannot reverse a transaction without entries.")

    reversal_request = PostingRequest(
        currency=original.currency,
        description=description,
        source_type=source_type,
        source_reference=source_reference,
        reversal_of_id=original.id,
        lines=tuple(
            PostingLine(
                account_id=entry.account_id,
                side=EntrySide.CREDIT if entry.side is EntrySide.DEBIT else EntrySide.DEBIT,
                amount=entry.amount,
                memo=(f"Reversal of {entry.memo}"[:250] if entry.memo else "Reversal"),
            )
            for entry in original.entries
        ),
    )
    session.rollback()
    return post_transaction(session, reversal_request)
