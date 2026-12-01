from decimal import Decimal

import pytest
from hypothesis import given, strategies as st
from hypothesis import HealthCheck, settings
from sqlalchemy.orm import Session

from reconai.ledger.models import (
    AccountBalanceSnapshot,
    EntrySide,
    LedgerEntry,
    LedgerTransaction,
    TransactionStatus,
)
from reconai.ledger.service import (
    IdempotencyConflict,
    InvalidPosting,
    PostingLine,
    PostingRequest,
    get_account_balance,
    post_transaction,
    rebuild_balance_snapshot,
    reverse_transaction,
)


def request(cash_id, clearing_id, amount="10.00", **kwargs):
    return PostingRequest(
        currency="USD",
        description="Captured payment",
        source_type=kwargs.get("source_type", "payment_capture"),
        source_reference=kwargs.get("source_reference", "capture-1"),
        lines=(
            PostingLine(cash_id, EntrySide.DEBIT, Decimal(amount)),
            PostingLine(clearing_id, EntrySide.CREDIT, Decimal(amount)),
        ),
    )


def test_posts_balanced_journal_and_updates_snapshots(session: Session, accounts):
    cash, clearing = accounts
    txn = post_transaction(session, request(cash.id, clearing.id))

    assert txn.status is TransactionStatus.POSTED
    assert len(txn.entries) == 2
    assert sum(e.amount for e in txn.entries if e.side is EntrySide.DEBIT) == Decimal("10.00")
    assert sum(e.amount for e in txn.entries if e.side is EntrySide.CREDIT) == Decimal("10.00")
    assert get_account_balance(session, cash.id) == Decimal("10.00000000")
    assert get_account_balance(session, clearing.id) == Decimal("-10.00000000")


def test_balance_snapshot_can_be_rebuilt_from_the_ledger(session: Session, accounts):
    cash, clearing = accounts
    post_transaction(session, request(cash.id, clearing.id))
    snapshot = session.get(AccountBalanceSnapshot, cash.id)
    snapshot.total_debits = Decimal("999")
    session.commit()

    rebuilt = rebuild_balance_snapshot(session, cash.id)

    assert rebuilt.total_debits == Decimal("10.00000000")
    assert rebuilt.total_credits == Decimal("0E-8")
    assert rebuilt.entry_count == 1


def test_repeated_source_reference_returns_existing_posting(session: Session, accounts):
    cash, clearing = accounts
    first = post_transaction(session, request(cash.id, clearing.id))
    replay = post_transaction(session, request(cash.id, clearing.id))

    assert replay.id == first.id
    assert session.query(LedgerEntry).count() == 2
    assert session.get(AccountBalanceSnapshot, cash.id).entry_count == 1


def test_same_source_with_different_payload_is_rejected(session: Session, accounts):
    cash, clearing = accounts
    post_transaction(session, request(cash.id, clearing.id))

    with pytest.raises(IdempotencyConflict):
        post_transaction(session, request(cash.id, clearing.id, amount="12.00"))

    assert get_account_balance(session, cash.id) == Decimal("10.00000000")


@pytest.mark.parametrize(
    "lines",
    [
        (),
        (PostingLine("00000000-0000-0000-0000-000000000001", EntrySide.DEBIT, Decimal("1")),),
    ],
)
def test_rejects_journals_with_fewer_than_two_entries(lines):
    with pytest.raises(InvalidPosting):
        post_transaction(
            Session(),
            PostingRequest(currency="USD", description="invalid", lines=lines),
        )


def test_invalid_posting_leaves_no_journal_or_balance_change(session: Session, accounts):
    cash, clearing = accounts
    unbalanced = PostingRequest(
        currency="USD",
        description="Unbalanced",
        source_type="payment_capture",
        source_reference="bad-capture",
        lines=(
            PostingLine(cash.id, EntrySide.DEBIT, Decimal("10.00")),
            PostingLine(clearing.id, EntrySide.CREDIT, Decimal("9.99")),
        ),
    )

    with pytest.raises(InvalidPosting, match="not balanced"):
        post_transaction(session, unbalanced)

    assert session.query(LedgerTransaction).count() == 0
    assert get_account_balance(session, cash.id) == Decimal("0E-8")


def test_currency_mismatch_is_rejected(session: Session, accounts):
    cash, clearing = accounts
    with pytest.raises(InvalidPosting, match="transaction currency"):
        post_transaction(
            session,
            PostingRequest(
                currency="EUR",
                description="Wrong currency",
                lines=(
                    PostingLine(cash.id, EntrySide.DEBIT, Decimal("1")),
                    PostingLine(clearing.id, EntrySide.CREDIT, Decimal("1")),
                ),
            ),
        )


def test_reversal_posts_exactly_opposite_entries(session: Session, accounts):
    cash, clearing = accounts
    original = post_transaction(session, request(cash.id, clearing.id, amount="23.45"))
    reversal = reverse_transaction(
        session,
        transaction_id=original.id,
        source_type="payment_refund",
        source_reference="refund-1",
        description="Refund captured payment",
    )

    assert reversal.reversal_of_id == original.id
    assert [(line.account_id, line.side, line.amount) for line in reversal.entries] == [
        (cash.id, EntrySide.CREDIT, Decimal("23.45")),
        (clearing.id, EntrySide.DEBIT, Decimal("23.45")),
    ]
    assert get_account_balance(session, cash.id) == Decimal("0E-8")


def test_reversal_is_idempotent_and_an_original_can_only_be_reversed_once(
    session: Session, accounts
):
    cash, clearing = accounts
    original = post_transaction(session, request(cash.id, clearing.id))
    first = reverse_transaction(
        session,
        transaction_id=original.id,
        source_type="payment_refund",
        source_reference="refund-1",
        description="Refund captured payment",
    )
    replay = reverse_transaction(
        session,
        transaction_id=original.id,
        source_type="payment_refund",
        source_reference="refund-1",
        description="Refund captured payment",
    )

    assert replay.id == first.id
    with pytest.raises(IdempotencyConflict, match="already has"):
        reverse_transaction(
            session,
            transaction_id=original.id,
            source_type="payment_refund",
            source_reference="refund-2",
            description="Second refund attempt",
        )


@pytest.mark.parametrize("amount", [0.1, Decimal("NaN"), Decimal("Infinity"), Decimal("1.000000001")])
def test_rejects_non_decimal_or_out_of_range_amounts(amount):
    from reconai.ledger.service import _validated_amount

    with pytest.raises(InvalidPosting):
        _validated_amount(amount)


@settings(suppress_health_check=[HealthCheck.function_scoped_fixture])
@given(amount_minor=st.integers(min_value=1, max_value=100_000_000))
def test_integer_minor_unit_postings_always_balance(session: Session, accounts, amount_minor):
    cash, clearing = accounts
    amount = Decimal(amount_minor) / Decimal(100)
    txn = post_transaction(
        session,
        request(
            cash.id,
            clearing.id,
            amount=str(amount),
            source_type="property_test",
            source_reference=f"case-{amount_minor}",
        ),
    )
    debits = sum(line.amount for line in txn.entries if line.side is EntrySide.DEBIT)
    credits = sum(line.amount for line in txn.entries if line.side is EntrySide.CREDIT)
    assert debits == credits == amount
