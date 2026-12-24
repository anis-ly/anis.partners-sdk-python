"""Immutable wire models of the exchanges a transfer operator runs."""

import re
from dataclasses import dataclass
from dataclasses import field as dataclass_field
from datetime import datetime
from enum import StrEnum
from typing import cast
from uuid import UUID

from anis_partners.models._json import (
    JsonObject,
    field,
    identifier,
    integer,
    lenient_enum,
    model_json,
    object_data,
    text,
    timestamp,
    wire_value,
)
from anis_partners.models.direct_recharge_products import DirectRechargePayout
from anis_partners.models.direct_recharges import DirectRechargeRecipientValue
from anis_partners.models.money import Money

_PARTIAL_AMOUNT = re.compile(r"[0-9]{1,15}\.[0-9]{3}\Z")


class OperatorExchangeStatus(StrEnum):
    """The state of an exchange as the operator of its transfer sees it."""

    UNKNOWN = "unknown"
    AWAITING_PAYMENT = "awaitingPayment"
    PAYMENT_FAILED = "paymentFailed"
    IN_PROGRESS = "inProgress"
    REJECTED_AWAITING_REFUND = "rejectedAwaitingRefund"
    REJECTED_WITH_REFUND = "rejectedWithRefund"
    SUSPENDED_DATA_ERROR = "suspendedDataError"
    COMPLETED = "completed"
    RESERVED = "reserved"
    COMPLETING = "completing"
    TRANSFERRED = "transferred"
    PENDING = "pending"
    PARTIALLY_REFUNDED_AWAITING_REFUND = "partiallyRefundedAwaitingRefund"
    PARTIALLY_REFUNDED = "partiallyRefunded"
    REFUND_AWAITING_APPROVAL = "refundAwaitingApproval"


class OperatorRefundType(StrEnum):
    """How much of an exchange a refund covers. Partial refunds are not generally available yet."""

    UNKNOWN = "unknown"
    FULL = "full"
    PARTIAL = "partial"


class OperatorRefundStatus(StrEnum):
    """Where a refund request stands; pending waits for a decision by Anis staff."""

    UNKNOWN = "unknown"
    PENDING = "pending"
    APPROVED = "approved"
    REJECTED = "rejected"


def _require(value: JsonObject, model: str, *names: str) -> None:
    if any(value.get(name) is None for name in names):
        raise ValueError(f"{model} is missing a required member.")


@dataclass(frozen=True, slots=True)
class OperatorTransferReference:
    """The transfer an exchange was bought on."""

    id: UUID
    title: str

    @classmethod
    def from_json(cls, data: object) -> "OperatorTransferReference":
        value = object_data(data)
        _require(value, "OperatorTransferReference", "id", "title")
        return cls(identifier(field(value, "id")), text(field(value, "title"), "") or "")

    def to_json(self) -> dict[str, object]:
        return model_json(self)


@dataclass(frozen=True, slots=True)
class OperatorExchangeLocation:
    """Where an exchange is delivered."""

    id: UUID
    name: str | None = None

    @classmethod
    def from_json(cls, data: object) -> "OperatorExchangeLocation":
        value = object_data(data)
        _require(value, "OperatorExchangeLocation", "id")
        return cls(identifier(field(value, "id")), text(field(value, "name")))

    def to_json(self) -> dict[str, object]:
        return model_json(self)


@dataclass(frozen=True, slots=True)
class OperatorRefundRequest:
    """A refund this application asked for, with Anis's decision once it is taken."""

    request_id: UUID
    type: OperatorRefundType
    reason: str
    status: OperatorRefundStatus
    requested_at: datetime
    refunded_payout: str | None = None
    decided_at: datetime | None = None
    rejection_reason: str | None = None

    @classmethod
    def from_json(cls, data: object) -> "OperatorRefundRequest":
        value = object_data(data)
        _require(value, "OperatorRefundRequest", "requestId", "type", "reason", "status", "requestedAt")
        return cls(
            identifier(field(value, "requestId")),
            lenient_enum(OperatorRefundType, field(value, "type"), OperatorRefundType.UNKNOWN),
            text(field(value, "reason"), "") or "",
            lenient_enum(OperatorRefundStatus, field(value, "status"), OperatorRefundStatus.UNKNOWN),
            cast(datetime, timestamp(field(value, "requestedAt"))),
            text(field(value, "refundedPayout")),
            timestamp(field(value, "decidedAt")),
            text(field(value, "rejectionReason")),
        )

    def to_json(self) -> dict[str, object]:
        return model_json(self)


@dataclass(frozen=True, slots=True)
class OperatorExchange:
    """An exchange on a transfer this application operates: the recipient's personal data, never who bought it."""

    exchange_id: UUID
    number: int
    status: OperatorExchangeStatus
    transfer: OperatorTransferReference
    payout: DirectRechargePayout
    price: Money
    extra_fee: Money
    commission: Money
    total: Money
    location: OperatorExchangeLocation
    recipient: tuple[DirectRechargeRecipientValue, ...] = dataclass_field(repr=False)
    requested_at: datetime
    refunded_payout: str
    refund_requests: tuple[OperatorRefundRequest, ...]
    note: str | None = dataclass_field(default=None, repr=False)
    reference_number: str | None = dataclass_field(default=None, repr=False)
    completed_at: datetime | None = None
    raw_status: str | None = dataclass_field(default=None, repr=False)

    @classmethod
    def from_json(cls, data: object) -> "OperatorExchange":
        value = object_data(data)
        _require(
            value,
            "OperatorExchange",
            "exchangeId",
            "number",
            "status",
            "transfer",
            "payout",
            "price",
            "extraFee",
            "commission",
            "total",
            "location",
            "recipient",
            "requestedAt",
            "refundedPayout",
            "refundRequests",
        )
        recipient, refunds = field(value, "recipient"), field(value, "refundRequests")
        if not isinstance(recipient, list) or not isinstance(refunds, list):
            raise ValueError("recipient and refundRequests must be JSON arrays.")
        return cls(
            identifier(field(value, "exchangeId")),
            integer(field(value, "number")),
            lenient_enum(OperatorExchangeStatus, field(value, "status"), OperatorExchangeStatus.UNKNOWN),
            OperatorTransferReference.from_json(field(value, "transfer")),
            DirectRechargePayout.from_json(field(value, "payout")),
            Money.from_json(field(value, "price")),
            Money.from_json(field(value, "extraFee")),
            Money.from_json(field(value, "commission")),
            Money.from_json(field(value, "total")),
            OperatorExchangeLocation.from_json(field(value, "location")),
            tuple(DirectRechargeRecipientValue.from_json(item) for item in recipient),
            cast(datetime, timestamp(field(value, "requestedAt"))),
            text(field(value, "refundedPayout"), "") or "",
            tuple(OperatorRefundRequest.from_json(item) for item in refunds),
            text(field(value, "note")),
            text(field(value, "referenceNumber")),
            timestamp(field(value, "completedAt")),
            text(field(value, "status")),
        )

    def to_json(self) -> dict[str, object]:
        result = model_json(self)
        result.pop("rawStatus", None)
        if self.raw_status is not None:
            result["status"] = self.raw_status
        return result


@dataclass(frozen=True, slots=True)
class OperatorExchangesQuery:
    """Optional filters by request date; a window holds at most 31 days and is the last 7 by default."""

    transfer_id: UUID | None = None
    status: OperatorExchangeStatus | None = None
    from_: datetime | None = None
    to: datetime | None = None
    cursor: str | None = None
    page_size: int | None = None

    def to_json(self) -> dict[str, object]:
        result = model_json(self)
        result.pop("from_", None)
        if self.from_ is not None:
            result["from"] = wire_value(self.from_)
        return result


@dataclass(frozen=True, slots=True)
class RequestOperatorRefundRequest:
    """A refund to ask for. Persist it with its idempotency key before sending."""

    type: OperatorRefundType
    reason: str
    refunded_payout: str | None = None

    def __post_init__(self) -> None:
        if self.type is OperatorRefundType.UNKNOWN:
            raise ValueError("Ask for a full or a partial refund.")
        if not 1 <= len(self.reason) <= 100:
            raise ValueError("The reason holds 1 to 100 characters.")
        if (self.type is OperatorRefundType.PARTIAL) != (self.refunded_payout is not None):
            raise ValueError("Only a partial refund carries an amount.")
        if self.refunded_payout is not None and not _PARTIAL_AMOUNT.match(self.refunded_payout):
            raise ValueError("The amount needs exactly three decimals, such as 12.500.")

    def to_json(self) -> dict[str, object]:
        return model_json(self)


@dataclass(frozen=True, slots=True)
class OperatorRefundAccepted:
    """A refund request Anis accepted for a decision. Nothing was refunded yet."""

    exchange_id: UUID
    request_id: UUID
    exchange_status: OperatorExchangeStatus

    @classmethod
    def from_json(cls, data: object) -> "OperatorRefundAccepted":
        value = object_data(data)
        _require(value, "OperatorRefundAccepted", "exchangeId", "requestId", "exchangeStatus")
        return cls(
            identifier(field(value, "exchangeId")),
            identifier(field(value, "requestId")),
            lenient_enum(OperatorExchangeStatus, field(value, "exchangeStatus"), OperatorExchangeStatus.UNKNOWN),
        )

    def to_json(self) -> dict[str, object]:
        return model_json(self)
