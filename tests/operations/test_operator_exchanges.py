"""The calls of a transfer operator through the real pipeline: what is sent, what is read, and every refusal."""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator, Awaitable, Callable
from datetime import UTC, datetime
from typing import cast
from uuid import UUID

import httpx
import pytest

from anis_partners import (
    AnisApiError,
    AnisPartnersClient,
    AsyncAnisPartnersClient,
    ClientOptions,
    IdempotencyConflictError,
    MalformedResponseError,
    OperatorExchange,
    OperatorExchangesQuery,
    OperatorExchangeStatus,
    OperatorRefundStatus,
    OperatorRefundType,
    RequestOperatorRefundRequest,
)
from tests.support.partner import SIGNER
from tests.support.sdk_wire import SignedMockWire, WireAnswer

_EXCHANGE = UUID("7d4e1a90-5b2c-4e7f-8a13-0c9d6e2b4f81")
_TRANSFER = UUID("e7c2a9d4-1b3f-4a85-9c60-8d2e4f7b1a93")
_REQUEST = UUID("3f0a5c1e-8d27-4b96-9e42-71c5d8a6b013")
_KEY = UUID("11111111-1111-4111-8111-111111111111")
_REASON = "The order cannot be delivered"
_FULL = RequestOperatorRefundRequest(OperatorRefundType.FULL, _REASON)
_ACCEPTED = json.dumps(
    {"exchangeId": str(_EXCHANGE), "requestId": str(_REQUEST), "exchangeStatus": "refundAwaitingApproval"}
).encode()


def _lyd(amount: str) -> dict[str, str]:
    return {"amount": amount, "currency": "LYD"}


def _exchange(**changes: object) -> dict[str, object]:
    return {
        "exchangeId": str(_EXCHANGE),
        "number": 4021,
        "status": "refundAwaitingApproval",
        "transfer": {"id": str(_TRANSFER), "title": "Demo transfer"},
        "payout": {"amount": "250.000", "currency": {"name": "USD"}},
        "price": _lyd("1310.000"),
        "extraFee": _lyd("0.000"),
        "commission": _lyd("10.000"),
        "total": _lyd("1320.000"),
        "location": {"id": "4b9e1a52-6c3d-4e07-8f21-9a0b1c2d3e4f"},
        "recipient": [{"key": "account", "value": "demo-account"}, {"key": "nickname", "value": ""}],
        "note": "demo-note",
        "requestedAt": "2030-01-01T10:00:00Z",
        "refundedPayout": "0.000",
        "refundRequests": [
            {
                "requestId": str(_REQUEST),
                "type": "full",
                "reason": _REASON,
                "status": "rejected",
                "requestedAt": "2030-01-02T08:30:00Z",
                "decidedAt": "2030-01-02T09:00:00Z",
                "rejectionReason": "Already on its way",
            }
        ],
        **changes,
    }


def _call(wire: SignedMockWire, asynchronous: bool, use: Callable[[AnisPartnersClient], object]) -> object:
    """Run the same call on either client; the async groups mirror the sync ones member by member."""
    options = ClientOptions("https://partners.test")
    if not asynchronous:
        with cast(httpx.Client, wire.client()) as http:
            answer = use(AnisPartnersClient(options, SIGNER, http_client=http))
            return answer if not hasattr(answer, "__next__") else list(cast("list[object]", answer))

    async def run() -> object:
        async with cast(httpx.AsyncClient, wire.client(async_client=True)) as http:
            client = AsyncAnisPartnersClient(options, SIGNER, http_client=http)
            answer = use(cast(AnisPartnersClient, client))
            if hasattr(answer, "__anext__"):
                return [item async for item in cast("AsyncIterator[object]", answer)]
            return await cast("Awaitable[object]", answer)

    return asyncio.run(run())


def _sent(wire: SignedMockWire) -> list[httpx.Request]:
    """Leave out the client's own read of the published signing keys."""
    return [request for request in wire.requests if request.url.path.startswith("/v1/")]


def _answering(status: int, body: bytes) -> SignedMockWire:
    return SignedMockWire(lambda request: WireAnswer(status, body, None))


both_clients = pytest.mark.parametrize("asynchronous", [False, True], ids=["sync", "async"])


@both_clients
def test_walk_sends_every_filter_and_keeps_it_on_the_next_page(asynchronous: bool) -> None:
    def answer(request: httpx.Request) -> WireAnswer:
        cursor = None if "cursor" in request.url.params else "n+1/="
        return WireAnswer(200, json.dumps({"items": [_exchange()], "nextCursor": cursor}).encode(), None)

    wire = SignedMockWire(answer)
    query = OperatorExchangesQuery(
        _TRANSFER,
        OperatorExchangeStatus.REFUND_AWAITING_APPROVAL,
        datetime(2030, 1, 1, tzinfo=UTC),
        datetime(2030, 1, 8, tzinfo=UTC),
        page_size=100,
    )
    seen = _call(wire, asynchronous, lambda client: client.operator_exchanges.get_operator_exchanges(query))
    assert len(cast("list[object]", seen)) == 2
    first, second = (dict(request.url.params) for request in _sent(wire))
    assert first == {
        "transferId": str(_TRANSFER),
        "status": "refundAwaitingApproval",
        "from": "2030-01-01T00:00:00Z",
        "to": "2030-01-08T00:00:00Z",
        "pageSize": "100",
    }
    assert second == {**first, "cursor": "n+1/="}


@both_clients
def test_read_keeps_an_empty_optional_value_and_the_decision_and_hides_personal_data(asynchronous: bool) -> None:
    wire = _answering(200, json.dumps(_exchange()).encode())
    read = cast(OperatorExchange, _call(wire, asynchronous, lambda client: client.operator_exchanges.get(_EXCHANGE)))
    assert [entry.value for entry in read.recipient] == ["demo-account", ""]
    assert read.refund_requests[0].status is OperatorRefundStatus.REJECTED
    assert read.refund_requests[0].rejection_reason == "Already on its way"
    assert read.completed_at is None
    assert "demo-account" not in repr(read)
    assert "demo-note" not in repr(read)
    assert read.to_json() == _exchange()


def test_state_newer_than_the_sdk_is_unknown_and_keeps_its_name() -> None:
    read = OperatorExchange.from_json(_exchange(status="aStateFromTheFuture"))
    assert read.status is OperatorExchangeStatus.UNKNOWN
    assert read.to_json()["status"] == "aStateFromTheFuture"


@both_clients
def test_answer_about_another_exchange_is_refused(asynchronous: bool) -> None:
    wire = _answering(200, json.dumps(_exchange()).encode())
    with pytest.raises(MalformedResponseError):
        _call(wire, asynchronous, lambda client: client.operator_exchanges.get(_TRANSFER))


@both_clients
@pytest.mark.parametrize(
    ("request_", "body"),
    [
        (_FULL, {"type": "full", "reason": _REASON}),
        (
            RequestOperatorRefundRequest(OperatorRefundType.PARTIAL, _REASON, "12.500"),
            {"type": "partial", "reason": _REASON, "refundedPayout": "12.500"},
        ),
    ],
    ids=["full", "partial"],
)
def test_refund_is_sent_once_under_the_saved_key(
    asynchronous: bool, request_: RequestOperatorRefundRequest, body: dict[str, str]
) -> None:
    wire = _answering(202, _ACCEPTED)
    accepted = _call(
        wire, asynchronous, lambda client: client.operator_exchanges.request_refund(_EXCHANGE, _KEY, request_)
    )
    assert getattr(accepted, "request_id", None) == _REQUEST
    (sent,) = _sent(wire)
    assert sent.url.path == f"/v1/operator/exchanges/{_EXCHANGE}/refund-requests"
    assert sent.headers["Idempotency-Key"] == str(_KEY)
    assert '"idempotency-key"' in sent.headers["Signature-Input"]
    assert json.loads(sent.content) == body


@both_clients
@pytest.mark.parametrize(
    ("status", "code", "error"),
    [
        (409, "refund_request_pending", AnisApiError),
        (409, "refund_not_allowed", AnisApiError),
        (409, "idempotency_conflict", IdempotencyConflictError),
        (503, "dependency_unavailable", AnisApiError),
    ],
)
def test_refusal_is_raised_and_never_resent(
    asynchronous: bool, status: int, code: str, error: type[AnisApiError]
) -> None:
    wire = _answering(
        status, json.dumps({"type": "about:blank", "title": "t", "status": status, "code": code}).encode()
    )
    with pytest.raises(error) as refused:
        _call(wire, asynchronous, lambda client: client.operator_exchanges.request_refund(_EXCHANGE, _KEY, _FULL))
    assert refused.value.raw_code == code
    assert len(_sent(wire)) == 1


@both_clients
def test_refund_answer_that_is_not_the_acknowledgement_is_refused(asynchronous: bool) -> None:
    with pytest.raises(MalformedResponseError):
        _call(
            _answering(200, _ACCEPTED),
            asynchronous,
            lambda client: client.operator_exchanges.request_refund(_EXCHANGE, _KEY, _FULL),
        )


@pytest.mark.parametrize(
    ("type_", "reason", "amount"),
    [
        (OperatorRefundType.UNKNOWN, "r", None),
        (OperatorRefundType.FULL, "", None),
        (OperatorRefundType.FULL, "r" * 101, None),
        (OperatorRefundType.FULL, "r", "1.000"),
        (OperatorRefundType.PARTIAL, "r", None),
        (OperatorRefundType.PARTIAL, "r", "12.5"),
    ],
)
def test_refund_that_anis_would_refuse_is_stopped_locally(
    type_: OperatorRefundType, reason: str, amount: str | None
) -> None:
    with pytest.raises(ValueError, match=r"refund|reason|decimals"):
        RequestOperatorRefundRequest(type_, reason, amount)
