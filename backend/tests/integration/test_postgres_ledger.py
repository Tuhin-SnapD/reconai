from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from decimal import Decimal
import os
from uuid import uuid4

import pytest
from sqlalchemy import create_engine, select, text, update
from sqlalchemy.exc import DBAPIError, IntegrityError
from sqlalchemy.orm import Session

from reconai.ledger.models import (
    AccountBalanceSnapshot,
    AccountType,
    EntrySide,
    LedgerEntry,
    LedgerTransaction,
    TransactionStatus,
)
from reconai.ledger.service import (
    PostingLine,
    PostingRequest,
    create_account,
    get_account_balance,
    post_transaction,
)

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
        name=f"{label} integration account",
        currency="USD",
        account_type=AccountType.ASSET,
        normal_balance=EntrySide.DEBIT,
    )


def payment_request(account_ids, *, source_reference: str, amount: Decimal = Decimal("10.00")):
    debit_id, credit_id = account_ids
    return PostingRequest(
        currency="USD",
        description="PostgreSQL integration payment",
        source_type="integration_payment",
        source_reference=source_reference,
        lines=(
            PostingLine(debit_id, EntrySide.DEBIT, amount),
            PostingLine(credit_id, EntrySide.CREDIT, amount),
        ),
    )


def test_postgresql_rejects_mutation_of_posted_transactions(engine):
    with Session(engine, expire_on_commit=False) as session:
        debit = new_account(session, "immutable-debit")
        credit = new_account(session, "immutable-credit")
        transaction = post_transaction(
            session,
            payment_request((debit.id, credit.id), source_reference=uuid4().hex),
        )

    with pytest.raises(DBAPIError):
        with engine.begin() as connection:
            connection.execute(
                update(LedgerTransaction)
                .where(LedgerTransaction.id == transaction.id)
                .values(description="tampered")
            )

    with Session(engine) as session:
        persisted = session.get(LedgerTransaction, transaction.id)
        assert persisted.description == "PostgreSQL integration payment"
        with pytest.raises(DBAPIError):
            with engine.begin() as connection:
                connection.execute(
                    update(LedgerEntry)
                    .where(LedgerEntry.transaction_id == transaction.id)
                    .values(memo="tampered")
                )


def test_postgresql_rejects_unbalanced_journal_at_commit(engine):
    with Session(engine, expire_on_commit=False) as session:
        account = new_account(session, "unbalanced")

    transaction_id = uuid4()
    with pytest.raises(IntegrityError, match="not balanced"):
        with engine.begin() as connection:
            connection.execute(
                LedgerTransaction.__table__.insert().values(
                    id=transaction_id,
                    currency="USD",
                    status=TransactionStatus.DRAFT,
                    description="intentionally unbalanced test journal",
                )
            )
            connection.execute(
                LedgerEntry.__table__.insert().values(
                    id=uuid4(),
                    transaction_id=transaction_id,
                    account_id=account.id,
                    currency="USD",
                    line_number=1,
                    side=EntrySide.DEBIT,
                    amount=Decimal("1.00"),
                )
            )
            connection.execute(
                update(LedgerTransaction.__table__)
                .where(LedgerTransaction.id == transaction_id)
                .values(status="posted", posted_at=datetime.now(UTC))
            )


def test_concurrent_duplicate_posting_is_once_only(engine):
    with Session(engine, expire_on_commit=False) as session:
        debit = new_account(session, "duplicate-debit")
        credit = new_account(session, "duplicate-credit")

    request = payment_request((debit.id, credit.id), source_reference=uuid4().hex)

    def post():
        with Session(engine, expire_on_commit=False) as session:
            return post_transaction(session, request).id

    with ThreadPoolExecutor(max_workers=2) as pool:
        transaction_ids = list(pool.map(lambda _: post(), range(2)))

    assert transaction_ids[0] == transaction_ids[1]
    with Session(engine) as session:
        assert get_account_balance(session, debit.id) == Decimal("10.00000000")
        snapshot = session.get(AccountBalanceSnapshot, debit.id)
        assert snapshot.entry_count == 1
        assert session.scalar(
            select(text("count(*)")).select_from(LedgerTransaction.__table__).where(
                LedgerTransaction.source_reference == request.source_reference
            )
        ) == 1


def test_concurrent_postings_serialize_account_balance_updates(engine):
    with Session(engine, expire_on_commit=False) as session:
        debit = new_account(session, "concurrent-debit")
        credit = new_account(session, "concurrent-credit")

    def post(index: int):
        with Session(engine, expire_on_commit=False) as session:
            return post_transaction(
                session,
                payment_request(
                    (debit.id, credit.id),
                    source_reference=f"{uuid4().hex}-{index}",
                ),
            ).id

    with ThreadPoolExecutor(max_workers=4) as pool:
        list(pool.map(post, range(4)))

    with Session(engine) as session:
        assert get_account_balance(session, debit.id) == Decimal("40.00000000")
        snapshot = session.get(AccountBalanceSnapshot, debit.id)
        assert snapshot.entry_count == 4
