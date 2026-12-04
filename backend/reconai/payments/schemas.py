from datetime import datetime
from decimal import Decimal, InvalidOperation
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator


class PaymentWebhookEvent(BaseModel):
    model_config = ConfigDict(extra="forbid")

    event_id: str = Field(min_length=1, max_length=160)
    event_type: Literal[
        "payment.authorized",
        "payment.captured",
        "payment.refunded",
        "payment.failed",
        "payment.cancelled",
    ]
    payment_id: str = Field(min_length=1, max_length=160)
    amount: Decimal
    payment_amount: Decimal
    currency: str = Field(min_length=3, max_length=3)
    occurred_at: datetime
    operation_id: str | None = Field(default=None, max_length=160)

    @field_validator("amount", "payment_amount", mode="before")
    @classmethod
    def parse_decimal_string(cls, value):
        if not isinstance(value, str):
            raise ValueError("monetary values must be decimal strings")
        try:
            result = Decimal(value)
        except InvalidOperation as exc:
            raise ValueError("monetary value is not a valid decimal") from exc
        if not result.is_finite():
            raise ValueError("monetary value must fit NUMERIC(28, 8) and be positive")
        integer_digits = max(0, len(result.as_tuple().digits) + result.as_tuple().exponent)
        if (
            result <= 0
            or max(0, -result.as_tuple().exponent) > 8
            or integer_digits > 20
        ):
            raise ValueError("monetary value must fit NUMERIC(28, 8) and be positive")
        return result

    @field_validator("currency")
    @classmethod
    def uppercase_currency(cls, value: str) -> str:
        value = value.upper()
        if not value.isascii() or not value.isalpha():
            raise ValueError("currency must be a three-letter ISO code")
        return value

    @field_validator("occurred_at")
    @classmethod
    def require_timezone(cls, value: datetime) -> datetime:
        if value.tzinfo is None or value.utcoffset() is None:
            raise ValueError("occurred_at must include a timezone")
        return value

    @model_validator(mode="after")
    def validate_event_amount(self):
        if self.amount > self.payment_amount:
            raise ValueError("event amount cannot exceed payment_amount")
        return self


class PaymentResponse(BaseModel):
    id: str
    provider: str
    provider_payment_id: str
    amount: str
    currency: str
    status: str
    captured_amount: str
    refunded_amount: str
    created_at: str


class PaymentEventResponse(BaseModel):
    id: str
    event_id: str
    provider: str
    payment_id: str
    event_type: str
    amount: str
    status: str
    attempts: int
    manual_retries: int
    last_error: str | None
    received_at: str
    processed_at: str | None
