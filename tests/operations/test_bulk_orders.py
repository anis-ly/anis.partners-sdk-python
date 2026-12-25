"""Buy several cards in one order through the real pipeline: what is sent, every outcome, and what never leaves."""

from __future__ import annotations

import asyncio
import json
from decimal import Decimal, localcontext
from pathlib import Path
from typing import cast
from uuid import UUID, uuid4

import httpx
import pytest

from anis_partners import (
    AnisApiError,
    AnisPartnersClient,
    AsyncAnisPartnersClient,
    BulkOrderLineRequest,
    ClientOptions,
    CreateBulkOrderRequest,
    ErrorCode,
    Money,
    OrderCompleted,
    OrderNotPlaced,
    OrderOutcomeUnknown,
    OrderReplayed,
    OrderResult,
    RefusedOrderLine,
)
from anis_partners.models.problem import Problem
from tests.support.partner import CARD, OPERATION, SIGNER, WALLET
from tests.support.sdk_wire import SignedMockWire, WireAnswer

_ITUNES = UUID("5e7c2a91-4f38-4d06-9b1a-8c3d6e0f2b57")
_INVOICE = UUID("c1a7e2d9-5b64-4f18-9e03-2d7a6c4b8f51")
_VECTORS = Path(__file__).resolve().parents[1] / "vectors"
_COMPLETED = json.loads((_VECTORS / "response/RS-011-bulk-order-201-created.json").read_text(encoding="utf-8"))[
    "response"
]["bodyUtf8"].encode()


def _line(card: UUID, quantity: int, price: str, currency: str = "LYD") -> BulkOrderLineRequest:
    return BulkOrderLineRequest(card, quantity, Money(Decimal(price), currency))


_LINES = (_line(CARD, 2, "10.500"), _line(_ITUNES, 1, "22.000"))
_ORDER = CreateBulkOrderRequest(_LINES, CreateBulkOrderRequest.total_of(_LINES), "DEMO-000001")


def _send(
    wire: SignedMockWire, asynchronous: bool, order: CreateBulkOrderRequest = _ORDER, *, resume: bool = False
) -> OrderResult:
    options = ClientOptions("https://partners.test")
    if not asynchronous:
        with cast(httpx.Client, wire.client()) as http:
            orders = AnisPartnersClient(options, SIGNER, http_client=http).orders
            call = orders.resume_bulk if resume else orders.create_bulk
            return call(wallet_id=WALLET, operation_id=OPERATION, order=order)

    async def run() -> OrderResult:
        async with cast(httpx.AsyncClient, wire.client(async_client=True)) as http:
            orders = AsyncAnisPartnersClient(options, SIGNER, http_client=http).orders
            call = orders.resume_bulk if resume else orders.create_bulk
            return await call(wallet_id=WALLET, operation_id=OPERATION, order=order)

    return asyncio.run(run())


def _answering(status: int, body: bytes, headers: dict[str, str] | None = None) -> SignedMockWire:
    return SignedMockWire(lambda request: WireAnswer(status, body, headers))


both_clients = pytest.mark.parametrize("asynchronous", [False, True], ids=["sync", "async"])


@both_clients
def test_the_lines_go_out_as_the_request_vector_writes_them(asynchronous: bool) -> None:
    """Hold the body to the cross-validated vector so member order and money text cannot drift."""
    wire = _answering(201, _COMPLETED)
    _send(wire, asynchronous)
    request = next(item for item in wire.requests if item.method == "POST")
    assert request.url.path == f"/v1/wallets/{WALLET}/bulk-orders"
    assert request.headers["Idempotency-Key"] == str(OPERATION)
    vector = (_VECTORS / "request/RQ-10-bulk-order-mutation.json").read_text(encoding="utf-8")
    assert json.loads(request.content) in [
        json.loads(value) for value in _strings(json.loads(vector)) if value.startswith('{"lines"')
    ]


def _strings(value: object) -> list[str]:
    if isinstance(value, str):
        return [value]
    if isinstance(value, dict):
        return [text for item in value.values() for text in _strings(item)]
    if isinstance(value, list):
        return [text for item in value for text in _strings(item)]
    return []


@both_clients
@pytest.mark.parametrize(("status", "resume"), [(201, False), (200, True)], ids=["fresh", "recovered"])
def test_a_completion_carries_one_invoice_its_lines_and_every_code(
    asynchronous: bool, status: int, resume: bool
) -> None:
    """Deliver the codes both on the first answer and on a resume that recovers a lost one."""
    result = _send(_answering(status, _COMPLETED), asynchronous, resume=resume)
    assert isinstance(result, OrderCompleted)
    assert (result.order.invoice_id, result.order.card_id, result.order.quantity) == (_INVOICE, None, None)
    assert [
        (line.card_id, line.quantity, line.total.to_wire_amount() if line.total else None)
        for line in result.order.lines or ()
    ] == [(CARD, 2, "21.000"), (_ITUNES, 1, "22.000")]
    assert [item.card.id if item.card else None for item in result.credentials] == [CARD, CARD, _ITUNES]


@both_clients
def test_a_replay_keeps_the_invoice_and_lines_without_codes(asynchronous: bool) -> None:
    """Keep a replay distinct from a first completion."""
    body = {
        "operationId": str(OPERATION),
        "status": "completed",
        "invoiceId": str(_INVOICE),
        "lines": [{"cardId": str(CARD), "quantity": 2}],
    }
    wire = _answering(201, json.dumps(body).encode(), {"Idempotency-Replayed": "true"})
    result = _send(wire, asynchronous, resume=True)
    assert isinstance(result, OrderReplayed)
    assert result.order.invoice_id == _INVOICE
    assert [line.card_id for line in result.order.lines or ()] == [CARD]


@both_clients
def test_a_refusal_names_every_card_with_its_own_code(asynchronous: bool) -> None:
    """Let the caller order the other cards under a new id."""
    body = {
        "status": 409,
        "code": "card_unavailable",
        "extensions": {
            "lines": [
                {"cardId": str(CARD), "code": "card_unavailable"},
                {"cardId": str(_ITUNES), "code": "a_code_from_the_future"},
            ]
        },
    }
    result = _send(_answering(409, json.dumps(body).encode()), asynchronous)
    assert isinstance(result, OrderNotPlaced)
    assert isinstance(result.refusal, AnisApiError)
    assert result.refusal.refused_lines == (
        RefusedOrderLine(CARD, ErrorCode.CARD_UNAVAILABLE, "card_unavailable"),
        RefusedOrderLine(_ITUNES, ErrorCode.UNKNOWN, "a_code_from_the_future"),
    )


@pytest.mark.parametrize(
    "extensions",
    [None, 7, {"lines": "none"}, {"lines": [1, None, {"cardId": "x", "code": "y"}, {"cardId": str(CARD)}]}],
)
def test_a_refusal_that_names_no_readable_card_is_still_the_refusal(extensions: object) -> None:
    """Never turn an unreadable extension into a failed call."""
    problem = Problem.from_json({"status": 409, "code": "insufficient_balance", "extensions": extensions})
    assert AnisApiError(problem, 409).refused_lines == ()


@both_clients
def test_an_outage_leaves_the_outcome_unknown(asynchronous: bool) -> None:
    """Never report an infrastructure failure as a refusal."""
    result = _send(_answering(503, b'{"status":503,"code":"dependency_unavailable"}'), asynchronous)
    assert isinstance(result, OrderOutcomeUnknown)


def _of(total: str, *lines: BulkOrderLineRequest) -> CreateBulkOrderRequest:
    return CreateBulkOrderRequest(lines, Money(Decimal(total), "LYD"))


@both_clients
@pytest.mark.parametrize(
    "mistake",
    [
        pytest.param(_of("1", *()), id="no lines"),
        pytest.param(_of("21", *(_line(uuid4(), 1, "1") for _ in range(21))), id="21 lines"),
        pytest.param(_of("101", _line(CARD, 100, "1"), _line(_ITUNES, 1, "1")), id="101 cards"),
        pytest.param(_of("1", _line(CARD, 0, "1"), _line(_ITUNES, 1, "1")), id="a zero quantity"),
        pytest.param(_of("1", _line(CARD, 1, "0"), _line(_ITUNES, 1, "1")), id="a zero price"),
        pytest.param(_of("2", _line(CARD, 1, "1"), _line(CARD, 1, "1")), id="one card twice"),
        pytest.param(_of("2", _line(CARD, 1, "1"), _line(_ITUNES, 1, "1", "USD")), id="two currencies"),
        pytest.param(_of("43.001", *_LINES), id="a wrong total"),
    ],
)
def test_a_mistake_in_the_lines_never_leaves(asynchronous: bool, mistake: CreateBulkOrderRequest) -> None:
    """Refuse at the call site what the gateway would refuse."""
    wire = SignedMockWire()
    with pytest.raises(ValueError, match=r"bulk order|line|price|total"):
        _send(wire, asynchronous, mistake)
    assert wire.requests == []


def test_a_recorded_request_reads_back_and_totals_are_exact() -> None:
    """Resume from a journal must send the same order, and totals must not pass through floating point."""
    assert CreateBulkOrderRequest.from_json(json.loads(json.dumps(_ORDER.to_json()))) == _ORDER
    lines = [_line(CARD, 3, "0.001"), _line(_ITUNES, 1, "0.007")]
    assert CreateBulkOrderRequest.total_of(lines).to_wire_amount() == "0.010"
    with pytest.raises(ValueError, match="at least one line"):
        CreateBulkOrderRequest.total_of([])


def test_a_total_stays_exact_when_the_partner_lowered_the_decimal_precision() -> None:
    """A program that rounds its own numbers to three digits must still order at the exact total."""
    with localcontext() as context:
        context.prec = 3
        total = CreateBulkOrderRequest.total_of([_line(CARD, 7, "123.456"), _line(_ITUNES, 1, "1000.001")])
    assert total.to_wire_amount() == "1864.193"
