import os
import re
from decimal import Decimal, InvalidOperation
from pathlib import Path
from uuid import UUID

from fastapi import Depends, FastAPI, Header, HTTPException, Query, Request, status
from fastapi.responses import FileResponse, HTMLResponse, PlainTextResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, selectinload

from reconai.db import get_session
from reconai.ledger.models import (
    Account,
    AccountBalanceSnapshot,
    AccountType,
    EntrySide,
    LedgerTransaction,
    TransactionStatus,
)
from reconai.ledger.service import (
    AccountNotFound,
    IdempotencyConflict,
    InvalidPosting,
    PostingLine,
    PostingRequest,
    TransactionNotFound,
    create_account,
    get_account_balance,
    post_transaction,
    reverse_transaction,
)
from reconai.metrics import (
    PROMETHEUS_CONTENT_TYPE,
    collect_outbox_metrics,
    render_prometheus,
)
from reconai.payments.models import OutboxEvent, Payment, PaymentEvent
from reconai.payments.schemas import PaymentEventResponse, PaymentResponse, PaymentWebhookEvent
from reconai.payments.security import verify_operations_key, verify_webhook_signature
from reconai.payments.service import (
    PaymentEventConflict,
    PaymentEventNotDeadLetter,
    PaymentEventNotFound,
    fingerprint_event_payload,
    ingest_event,
    retry_dead_letter_event,
)

app = FastAPI(
    title="ReconAI Ledger API",
    version="0.1.0",
    description="Double-entry ledger foundation for ReconAI.",
)
FRONTEND_DIST = Path(__file__).resolve().parents[2] / "frontend-dist"
if (FRONTEND_DIST / "assets").is_dir():
    app.mount("/assets", StaticFiles(directory=FRONTEND_DIST / "assets"), name="assets")


class AccountCreate(BaseModel):
    code: str = Field(min_length=1, max_length=64)
    name: str = Field(min_length=1, max_length=160)
    currency: str = Field(min_length=3, max_length=3)
    account_type: AccountType
    normal_balance: EntrySide | None = None

    @field_validator("currency")
    @classmethod
    def uppercase_currency(cls, value: str) -> str:
        return value.upper()


class AccountResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    code: str
    name: str
    currency: str
    account_type: AccountType
    normal_balance: EntrySide
    is_active: bool


class PostingLineInput(BaseModel):
    account_id: UUID
    side: EntrySide
    amount: Decimal
    memo: str | None = Field(default=None, max_length=250)

    @field_validator("amount", mode="before")
    @classmethod
    def amount_must_be_decimal_string(cls, value):
        if not isinstance(value, str):
            raise TypeError("amount must be sent as a decimal string")
        try:
            return Decimal(value)
        except InvalidOperation as exc:
            raise ValueError("amount must be a valid decimal string") from exc


class PostingInput(BaseModel):
    currency: str = Field(min_length=3, max_length=3)
    description: str = Field(min_length=1, max_length=500)
    lines: list[PostingLineInput] = Field(min_length=2, max_length=1_000)
    source_type: str | None = Field(default=None, max_length=64)
    source_reference: str | None = Field(default=None, max_length=160)
    reversal_of_id: UUID | None = None


class LedgerEntryResponse(BaseModel):
    id: UUID
    account_id: UUID
    line_number: int
    side: EntrySide
    amount: str
    memo: str | None


class LedgerTransactionResponse(BaseModel):
    id: UUID
    currency: str
    status: str
    description: str
    source_type: str | None
    source_reference: str | None
    reversal_of_id: UUID | None
    created_at: str
    posted_at: str | None
    entries: list[LedgerEntryResponse]


class BalanceResponse(BaseModel):
    account_id: UUID
    currency: str
    balance: str


class AccountBalanceSummary(BaseModel):
    id: UUID
    code: str
    name: str
    currency: str
    account_type: AccountType
    normal_balance: EntrySide
    is_active: bool
    debit_total: str
    credit_total: str
    balance: str


class ReversalInput(BaseModel):
    source_type: str = Field(min_length=1, max_length=64)
    source_reference: str = Field(min_length=1, max_length=160)
    description: str = Field(min_length=1, max_length=500)


def _transaction_response(transaction: LedgerTransaction) -> LedgerTransactionResponse:
    return LedgerTransactionResponse(
        id=transaction.id,
        currency=transaction.currency,
        status=transaction.status.value,
        description=transaction.description,
        source_type=transaction.source_type,
        source_reference=transaction.source_reference,
        reversal_of_id=transaction.reversal_of_id,
        created_at=transaction.created_at.isoformat(),
        posted_at=transaction.posted_at.isoformat() if transaction.posted_at else None,
        entries=[
            LedgerEntryResponse(
                id=entry.id,
                account_id=entry.account_id,
                line_number=entry.line_number,
                side=entry.side,
                amount=format(entry.amount, "f"),
                memo=entry.memo,
            )
            for entry in transaction.entries
        ],
    )


@app.get("/", include_in_schema=False, response_class=HTMLResponse)
def dashboard():
    index_file = FRONTEND_DIST / "index.html"
    if index_file.is_file():
        return FileResponse(index_file)
    return HTMLResponse(
        '<!doctype html><html><body style="font:16px system-ui;background:#0c1016;color:#e7edf5;'
        'padding:40px"><h1>ReconAI Ledger Operations</h1><p>The frontend bundle is not built yet.</p>'
        "<p>Build the React client with <code>npm run build</code> in the frontend folder.</p>"
        '<a style="color:#73d6bd" href="/docs">Open the API reference</a></body></html>'
    )


@app.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok"}


@app.get("/metrics", include_in_schema=False)
def metrics(session: Session = Depends(get_session)) -> PlainTextResponse:
    body = render_prometheus(collect_outbox_metrics(session))
    return PlainTextResponse(body, media_type=PROMETHEUS_CONTENT_TYPE)


@app.post("/v1/accounts", response_model=AccountResponse, status_code=status.HTTP_201_CREATED)
def create_ledger_account(
    payload: AccountCreate,
    session: Session = Depends(get_session),
) -> Account:
    try:
        return create_account(
            session,
            code=payload.code,
            name=payload.name,
            currency=payload.currency,
            account_type=payload.account_type,
            normal_balance=payload.normal_balance,
        )
    except IntegrityError as exc:
        session.rollback()
        raise HTTPException(status_code=409, detail="Account code already exists") from exc
    except InvalidPosting as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@app.get("/v1/accounts", response_model=list[AccountResponse])
def list_ledger_accounts(session: Session = Depends(get_session)) -> list[Account]:
    return list(session.scalars(select(Account).order_by(Account.code)).all())


@app.get("/v1/accounts/summary", response_model=list[AccountBalanceSummary])
def account_summaries(
    currency: str | None = Query(default=None, min_length=3, max_length=3),
    session: Session = Depends(get_session),
) -> list[AccountBalanceSummary]:
    statement = (
        select(Account, AccountBalanceSnapshot)
        .join(AccountBalanceSnapshot, AccountBalanceSnapshot.account_id == Account.id)
        .where(Account.is_active.is_(True))
        .order_by(Account.code)
    )
    if currency:
        statement = statement.where(Account.currency == currency.upper())
    summaries = []
    for account, snapshot in session.execute(statement):
        balance = (
            snapshot.total_debits - snapshot.total_credits
            if account.normal_balance is EntrySide.DEBIT
            else snapshot.total_credits - snapshot.total_debits
        )
        summaries.append(
            AccountBalanceSummary(
                id=account.id,
                code=account.code,
                name=account.name,
                currency=account.currency,
                account_type=account.account_type,
                normal_balance=account.normal_balance,
                is_active=account.is_active,
                debit_total=format(snapshot.total_debits, "f"),
                credit_total=format(snapshot.total_credits, "f"),
                balance=format(balance, "f"),
            )
        )
    return summaries


@app.get("/v1/accounts/{account_id}/balance", response_model=BalanceResponse)
def account_balance(account_id: UUID, session: Session = Depends(get_session)) -> BalanceResponse:
    try:
        balance = get_account_balance(session, account_id)
    except AccountNotFound as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    account = session.get(Account, account_id)
    assert account is not None
    return BalanceResponse(account_id=account_id, currency=account.currency, balance=str(balance))


@app.post(
    "/v1/ledger/transactions",
    response_model=LedgerTransactionResponse,
    status_code=status.HTTP_201_CREATED,
)
def post_ledger_transaction(
    payload: PostingInput,
    session: Session = Depends(get_session),
) -> LedgerTransactionResponse:
    try:
        transaction = post_transaction(
            session,
            PostingRequest(
                currency=payload.currency,
                description=payload.description,
                source_type=payload.source_type,
                source_reference=payload.source_reference,
                reversal_of_id=payload.reversal_of_id,
                lines=tuple(
                    PostingLine(
                        account_id=line.account_id,
                        side=line.side,
                        amount=line.amount,
                        memo=line.memo,
                    )
                    for line in payload.lines
                ),
            ),
        )
        return _transaction_response(transaction)
    except IdempotencyConflict as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except AccountNotFound as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except InvalidPosting as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@app.post(
    "/v1/ledger/transactions/{transaction_id}/reversals",
    response_model=LedgerTransactionResponse,
    status_code=status.HTTP_201_CREATED,
)
def reverse_ledger_transaction(
    transaction_id: UUID,
    payload: ReversalInput,
    session: Session = Depends(get_session),
) -> LedgerTransactionResponse:
    try:
        transaction = reverse_transaction(
            session,
            transaction_id=transaction_id,
            source_type=payload.source_type,
            source_reference=payload.source_reference,
            description=payload.description,
        )
        return _transaction_response(transaction)
    except (AccountNotFound, TransactionNotFound) as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except (IdempotencyConflict, InvalidPosting) as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@app.get("/v1/ledger/transactions/{transaction_id}", response_model=LedgerTransactionResponse)
def get_ledger_transaction(
    transaction_id: UUID,
    session: Session = Depends(get_session),
) -> LedgerTransactionResponse:
    transaction = session.scalar(
        select(LedgerTransaction).where(LedgerTransaction.id == transaction_id)
    )
    if transaction is None:
        raise HTTPException(status_code=404, detail="Ledger transaction not found")
    return _transaction_response(transaction)


@app.post("/v1/webhooks/{provider}", status_code=status.HTTP_202_ACCEPTED)
async def receive_payment_webhook(
    provider: str,
    request: Request,
    session: Session = Depends(get_session),
) -> dict[str, str | bool]:
    provider = provider.lower()
    if not re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,63}", provider):
        raise HTTPException(status_code=404, detail="Unknown payment provider")
    secret = os.getenv("RECONAI_WEBHOOK_SECRET", "")
    if not secret:
        raise HTTPException(status_code=503, detail="Webhook verification is not configured")
    body = await request.body()
    if not verify_webhook_signature(secret, request.headers.get("X-ReconAI-Signature"), body):
        raise HTTPException(status_code=401, detail="Invalid webhook signature")
    try:
        payload = PaymentWebhookEvent.model_validate_json(body)
    except ValidationError as exc:
        raise HTTPException(
            status_code=422,
            detail=exc.errors(include_url=False, include_input=False),
        ) from exc
    try:
        event, duplicate = ingest_event(
            session,
            provider=provider,
            payload=payload,
            payload_sha256=fingerprint_event_payload(payload),
        )
    except PaymentEventConflict as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return {"event_id": event.event_id, "status": event.status, "duplicate": duplicate}


@app.get("/v1/payments", response_model=list[PaymentResponse])
def list_payments(
    limit: int = Query(default=50, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
    session: Session = Depends(get_session),
) -> list[PaymentResponse]:
    payments = session.scalars(
        select(Payment)
        .order_by(Payment.created_at.desc(), Payment.id.desc())
        .limit(limit)
        .offset(offset)
    ).all()
    return [
        PaymentResponse(
            id=str(payment.id),
            provider=payment.provider,
            provider_payment_id=payment.provider_payment_id,
            amount=format(payment.amount, "f"),
            currency=payment.currency,
            status=payment.status,
            captured_amount=format(payment.captured_amount, "f"),
            refunded_amount=format(payment.refunded_amount, "f"),
            created_at=payment.created_at.isoformat(),
        )
        for payment in payments
    ]


@app.get("/v1/payment-events", response_model=list[PaymentEventResponse])
def list_payment_events(
    limit: int = Query(default=50, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
    session: Session = Depends(get_session),
) -> list[PaymentEventResponse]:
    rows = session.execute(
        select(PaymentEvent, OutboxEvent.manual_retries)
        .join(OutboxEvent, OutboxEvent.payment_event_id == PaymentEvent.id)
        .order_by(PaymentEvent.received_at.desc(), PaymentEvent.id.desc())
        .limit(limit)
        .offset(offset)
    ).all()
    return [
        PaymentEventResponse(
            id=str(event.id),
            event_id=event.event_id,
            provider=event.provider,
            payment_id=str(event.payment_id),
            event_type=event.event_type,
            amount=format(event.amount, "f"),
            status=event.status,
            attempts=event.attempts,
            manual_retries=manual_retries,
            last_error=event.last_error,
            received_at=event.received_at.isoformat(),
            processed_at=event.processed_at.isoformat() if event.processed_at else None,
        )
        for event, manual_retries in rows
    ]


@app.post(
    "/v1/payment-events/{event_id}/retry",
    response_model=PaymentEventResponse,
    status_code=status.HTTP_202_ACCEPTED,
)
def redrive_payment_event(
    event_id: UUID,
    x_operations_key: str | None = Header(default=None, alias="X-ReconAI-Operations-Key"),
    session: Session = Depends(get_session),
) -> PaymentEventResponse:
    operations_secret = os.getenv("RECONAI_OPERATIONS_SECRET", "")
    if not operations_secret:
        raise HTTPException(status_code=503, detail="Operations key is not configured")
    if not verify_operations_key(operations_secret, x_operations_key):
        raise HTTPException(status_code=401, detail="Invalid operations key")
    try:
        event = retry_dead_letter_event(session, event_id)
    except PaymentEventNotFound as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except PaymentEventNotDeadLetter as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    manual_retries = (
        session.scalar(
            select(OutboxEvent.manual_retries).where(OutboxEvent.payment_event_id == event.id)
        )
        or 0
    )
    return PaymentEventResponse(
        id=str(event.id),
        event_id=event.event_id,
        provider=event.provider,
        payment_id=str(event.payment_id),
        event_type=event.event_type,
        amount=format(event.amount, "f"),
        status=event.status,
        attempts=event.attempts,
        manual_retries=manual_retries,
        last_error=event.last_error,
        received_at=event.received_at.isoformat(),
        processed_at=event.processed_at.isoformat() if event.processed_at else None,
    )


@app.get("/v1/ledger/transactions", response_model=list[LedgerTransactionResponse])
def list_ledger_transactions(
    currency: str | None = Query(default=None, min_length=3, max_length=3),
    limit: int = Query(default=50, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
    session: Session = Depends(get_session),
) -> list[LedgerTransactionResponse]:
    statement = (
        select(LedgerTransaction)
        .options(selectinload(LedgerTransaction.entries))
        .where(LedgerTransaction.status == TransactionStatus.POSTED)
        .order_by(LedgerTransaction.posted_at.desc(), LedgerTransaction.id.desc())
        .limit(limit)
        .offset(offset)
    )
    if currency:
        statement = statement.where(LedgerTransaction.currency == currency.upper())
    return [_transaction_response(transaction) for transaction in session.scalars(statement).all()]
