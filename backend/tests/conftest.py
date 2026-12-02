from collections.abc import Iterator

import pytest
from sqlalchemy import create_engine, event
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from reconai.db import Base
from reconai.ledger.models import AccountType, EntrySide
from reconai.payments import models as payment_models  # noqa: F401 - register payment metadata
from reconai.ledger.service import create_account


@pytest.fixture
def session() -> Iterator[Session]:
    engine = create_engine(
        "sqlite+pysqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )

    @event.listens_for(engine, "connect")
    def enable_foreign_keys(connection, _record) -> None:
        cursor = connection.cursor()
        cursor.execute("PRAGMA foreign_keys=ON")
        cursor.close()

    Base.metadata.create_all(engine)
    with Session(engine, expire_on_commit=False) as db_session:
        yield db_session
    engine.dispose()


@pytest.fixture
def accounts(session: Session):
    cash = create_account(
        session,
        code="1000",
        name="Operating cash",
        currency="USD",
        account_type=AccountType.ASSET,
        normal_balance=EntrySide.DEBIT,
    )
    clearing = create_account(
        session,
        code="2100",
        name="Gateway clearing",
        currency="USD",
        account_type=AccountType.ASSET,
        normal_balance=EntrySide.DEBIT,
    )
    return cash, clearing
