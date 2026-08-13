"""Offline tests for the concrete controller adapters (Plan 3).

Every test drives the adapters with an :class:`httpx.MockTransport` — no network,
no environment reads. They assert the exact signer envelope, the fail-closed
refusals, the sanitized error contract (no token/payload leakage), the venue
parsing + every fail-closed read mode, and the health probe's path set,
unhealthy-on-failure behavior, no-raise guarantee, and critical-vs-unhealthy rule.
"""
from __future__ import annotations

from decimal import Decimal

import httpx
import pytest

from app.adapters import (
    HealthProbeAdapter,
    SignerControlAdapter,
    VenueReadAdapter,
)
from app.ports import ControllerPortUnavailable
from purp_trading_core.emergency import EmergencyExitPlan

_SIGNER_BASE = "http://signer.internal"
_VENUE_BASE = "http://venue.internal"
_TOKEN = "super-secret-internal-token-value"


# --------------------------------------------------------------------------- #
# Helpers
# --------------------------------------------------------------------------- #
def _signer_client(handler) -> httpx.Client:
    return httpx.Client(transport=httpx.MockTransport(handler))


def _reduce_only_plan(*, is_ask=True, qty="1.5", price="100.25", slip="40") -> EmergencyExitPlan:
    return EmergencyExitPlan(
        reduce_only=True,
        is_ask=is_ask,
        quantity=Decimal(qty),
        slippage_bps=Decimal(slip),
        limit_price=Decimal(price),
    )


def _build_signer(handler, *, token=_TOKEN, fencing=7, now_ms=1_000):
    captured: dict = {}

    def wrapped(request: httpx.Request) -> httpx.Response:
        captured["request"] = request
        return handler(request)

    client = _signer_client(wrapped)
    adapter = SignerControlAdapter(
        base_url=_SIGNER_BASE,
        internal_token=token,
        environment="mainnet",
        account_index=11,
        api_key_index=3,
        market_id=2,
        client=client,
        request_ttl_ms=15000,
        fencing_token_provider=lambda: fencing,
        now_ms=lambda: now_ms,
    )
    return adapter, captured


# --------------------------------------------------------------------------- #
# SignerControlAdapter — envelope + acceptance
# --------------------------------------------------------------------------- #
def test_submit_builds_exact_envelope_and_returns_ref():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "status": "submitted",
                "operation": "create_order",
                "code": 200,
                "submission_tx_hash": "0xabc123",
                "requires_reconciliation": True,
            },
        )

    adapter, captured = _build_signer(handler)
    ref = adapter.submit_reduce_only("42", _reduce_only_plan())

    assert ref == "0xabc123"
    request = captured["request"]
    assert str(request.url) == _SIGNER_BASE + "/v1/order"
    assert request.headers["x-internal-token"] == _TOKEN

    import json

    body = json.loads(request.content)
    assert body["operation"] == "create_order"
    assert body["environment"] == "mainnet"
    assert body["agent_id"] == 42
    assert body["lighter_account_index"] == 11
    assert body["api_key_index"] == 3
    assert body["market_id"] == 2
    assert body["fencing_token"] == 7
    assert body["fencing_token"] > 0
    assert body["expires_at_ms"] == 1_000 + 15000
    assert body["payload"]["reduce_only"] is True
    assert body["payload"]["side"] == "sell"  # is_ask -> sell
    assert body["payload"]["quantity"] == "1.5"
    assert body["payload"]["limit_price"] == "100.25"
    # request_id is a uuid4 string; idempotency_key is deterministic (asserted below).
    assert isinstance(body["request_id"], str) and body["request_id"]
    assert isinstance(body["idempotency_key"], str) and body["idempotency_key"]


def test_submit_side_is_buy_when_not_ask():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"status": "submitted", "submission_tx_hash": "h"})

    adapter, captured = _build_signer(handler)
    adapter.submit_reduce_only("42", _reduce_only_plan(is_ask=False))
    import json

    body = json.loads(captured["request"].content)
    assert body["payload"]["side"] == "buy"


def test_idempotency_key_is_deterministic_and_reused_on_retry():
    keys: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        import json

        keys.append(json.loads(request.content)["idempotency_key"])
        return httpx.Response(200, json={"status": "submitted", "submission_tx_hash": "h"})

    adapter, _ = _build_signer(handler)
    plan = _reduce_only_plan()
    adapter.submit_reduce_only("42", plan)
    adapter.submit_reduce_only("42", plan)  # SAME action retried

    assert keys[0] == keys[1]  # deterministic; a retry reuses the key
    assert keys[0].startswith("create_order:11:")


def test_idempotency_key_differs_for_widened_retry():
    keys: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        import json

        keys.append(json.loads(request.content)["idempotency_key"])
        return httpx.Response(200, json={"status": "submitted", "submission_tx_hash": "h"})

    adapter, _ = _build_signer(handler)
    adapter.submit_reduce_only("42", _reduce_only_plan(slip="40", price="100.25"))
    adapter.submit_reduce_only("42", _reduce_only_plan(slip="80", price="99.90"))
    assert keys[0] != keys[1]  # a widened (different) action -> different key


def test_cancel_builds_cancel_operation_envelope():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"status": "submitted", "operation": "cancel_order"})

    adapter, captured = _build_signer(handler)
    assert adapter.cancel_order("42", "order-99") is None
    import json

    body = json.loads(captured["request"].content)
    assert body["operation"] == "cancel_order"
    assert body["payload"]["venue_order_id"] == "order-99"
    assert body["idempotency_key"] == "cancel_order:11:order-99"


# --------------------------------------------------------------------------- #
# SignerControlAdapter — refusals + fail-closed
# --------------------------------------------------------------------------- #
def test_submit_refuses_non_reduce_only_plan_and_sends_nothing():
    sent = {"called": False}

    def handler(request: httpx.Request) -> httpx.Response:
        sent["called"] = True
        return httpx.Response(200, json={"status": "submitted"})

    adapter, _ = _build_signer(handler)
    bad_plan = EmergencyExitPlan(
        reduce_only=False,
        is_ask=True,
        quantity=Decimal("1"),
        slippage_bps=Decimal("10"),
        limit_price=Decimal("100"),
    )
    with pytest.raises(ControllerPortUnavailable):
        adapter.submit_reduce_only("42", bad_plan)
    assert sent["called"] is False  # NOTHING was sent


def test_non_positive_fencing_token_refuses_without_sending():
    sent = {"called": False}

    def handler(request: httpx.Request) -> httpx.Response:
        sent["called"] = True
        return httpx.Response(200, json={"status": "submitted"})

    adapter, _ = _build_signer(handler, fencing=0)
    with pytest.raises(ControllerPortUnavailable):
        adapter.submit_reduce_only("42", _reduce_only_plan())
    assert sent["called"] is False


def test_non_2xx_raises_sanitized_without_token_or_payload():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(503, json={"detail": "LIGHTER_ROBINHOOD_VENUE_FACTS_UNVERIFIED"})

    adapter, _ = _build_signer(handler)
    with pytest.raises(ControllerPortUnavailable) as exc:
        adapter.submit_reduce_only("42", _reduce_only_plan())
    message = str(exc.value)
    assert "503" in message
    assert _TOKEN not in message
    assert "reduce_only" not in message  # no payload field names leak
    assert "100.25" not in message  # no payload values leak


def test_timeout_raises_sanitized_controller_port_unavailable():
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectTimeout("timed out")

    adapter, _ = _build_signer(handler)
    with pytest.raises(ControllerPortUnavailable) as exc:
        adapter.submit_reduce_only("42", _reduce_only_plan())
    message = str(exc.value)
    assert _TOKEN not in message
    assert "100.25" not in message


def test_ack_not_confirming_acceptance_raises():
    def handler(request: httpx.Request) -> httpx.Response:
        # 2xx but the body does not confirm submission.
        return httpx.Response(200, json={"status": "rejected"})

    adapter, _ = _build_signer(handler)
    with pytest.raises(ControllerPortUnavailable):
        adapter.submit_reduce_only("42", _reduce_only_plan())


def test_is_available_requires_url_token_and_transport():
    ok = SignerControlAdapter(
        base_url=_SIGNER_BASE,
        internal_token=_TOKEN,
        environment="mainnet",
        account_index=1,
        api_key_index=0,
        market_id=0,
        client=httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(200))),
        fencing_token_provider=lambda: 1,
    )
    assert ok.is_available() is True

    no_token = SignerControlAdapter(
        base_url=_SIGNER_BASE,
        internal_token="",
        environment="mainnet",
        account_index=1,
        api_key_index=0,
        market_id=0,
        client=httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(200))),
        fencing_token_provider=lambda: 1,
    )
    assert no_token.is_available() is False

    no_transport = SignerControlAdapter(
        base_url=_SIGNER_BASE,
        internal_token=_TOKEN,
        environment="mainnet",
        account_index=1,
        api_key_index=0,
        market_id=0,
        fencing_token_provider=lambda: 1,
    )
    assert no_transport.is_available() is False


# --------------------------------------------------------------------------- #
# VenueReadAdapter — parsing
# --------------------------------------------------------------------------- #
def _venue(handler, *, now=None, staleness=10.0) -> VenueReadAdapter:
    return VenueReadAdapter(
        base_url=_VENUE_BASE,
        account_index=11,
        market_id=2,
        client=httpx.Client(transport=httpx.MockTransport(handler)),
        book_staleness_seconds=staleness,
        now=now,
    )


def test_reconciled_position_parses_signed_decimal():
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/api/v1/account"
        assert request.url.params["by"] == "index"
        assert request.url.params["value"] == "11"
        return httpx.Response(
            200,
            json={
                "code": 200,
                "accounts": [
                    {
                        "positions": [
                            {"market_id": 9, "sign": 1, "position": "5"},
                            {"market_id": 2, "sign": -1, "position": "3.25"},
                        ]
                    }
                ],
            },
        )

    pos = _venue(handler).reconciled_position("42")
    assert pos == Decimal("-3.25")
    assert isinstance(pos, Decimal)


def test_reconciled_position_flat_when_market_absent():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"code": 200, "accounts": [{"positions": []}]})

    assert _venue(handler).reconciled_position("42") == Decimal(0)


def test_reference_price_is_mid_of_top_of_book():
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/api/v1/orderBookOrders"
        return httpx.Response(
            200,
            json={
                "code": 200,
                "asks": [{"price": "101.00"}],
                "bids": [{"price": "99.00"}],
            },
        )

    price = _venue(handler).reference_price("42")
    assert price == Decimal("100")
    assert isinstance(price, Decimal)


def test_book_is_fresh_true_after_recent_fetch():
    clock = {"t": 1000.0}

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200, json={"code": 200, "asks": [{"price": "101"}], "bids": [{"price": "99"}]}
        )

    adapter = _venue(handler, now=lambda: clock["t"], staleness=10.0)
    assert adapter.reference_price("42") == Decimal("100")
    assert adapter.book_is_fresh("42") is True
    clock["t"] = 1005.0  # within window
    assert adapter.book_is_fresh("42") is True
    clock["t"] = 1020.0  # beyond staleness window
    assert adapter.book_is_fresh("42") is False


def test_open_order_ids_lists_order_indexes():
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/api/v1/accountActiveOrders"
        assert request.url.params["account_index"] == "11"
        assert request.url.params["market_id"] == "2"
        return httpx.Response(
            200,
            json={
                "code": 200,
                "orders": [
                    {"order_index": 100, "status": "open"},
                    {"order_index": 101, "status": "open"},
                ],
            },
        )

    assert list(_venue(handler).open_order_ids("42")) == ["100", "101"]


def test_unknown_order_outstanding_true_when_pending():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={"code": 200, "orders": [{"order_index": 1, "status": "pending"}]},
        )

    assert _venue(handler).unknown_order_outstanding("42") is True


def test_unknown_order_outstanding_false_when_all_resolved():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={"code": 200, "orders": [{"order_index": 1, "status": "open"}]},
        )

    assert _venue(handler).unknown_order_outstanding("42") is False


# --------------------------------------------------------------------------- #
# VenueReadAdapter — fail-closed modes
# --------------------------------------------------------------------------- #
def test_reference_price_none_and_book_not_fresh_on_error():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(500)

    adapter = _venue(handler)
    assert adapter.reference_price("42") is None
    assert adapter.book_is_fresh("42") is False


def test_reference_price_none_on_business_error_code():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"code": 400, "message": "bad"})

    assert _venue(handler).reference_price("42") is None


def test_reference_price_none_on_one_sided_book():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"code": 200, "asks": [{"price": "101"}], "bids": []})

    adapter = _venue(handler)
    assert adapter.reference_price("42") is None
    assert adapter.book_is_fresh("42") is False


def test_unknown_order_outstanding_true_on_error():
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("boom")

    assert _venue(handler).unknown_order_outstanding("42") is True


def test_unknown_order_outstanding_true_on_malformed():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"code": 200})  # no 'orders'

    assert _venue(handler).unknown_order_outstanding("42") is True


def test_reconciled_position_raises_on_error():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(503)

    with pytest.raises(ControllerPortUnavailable):
        _venue(handler).reconciled_position("42")


def test_open_order_ids_raises_on_error():
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("slow")

    with pytest.raises(ControllerPortUnavailable):
        _venue(handler).open_order_ids("42")


# --------------------------------------------------------------------------- #
# HealthProbeAdapter
# --------------------------------------------------------------------------- #
def _health(handler, *, db_ping=None) -> HealthProbeAdapter:
    return HealthProbeAdapter(
        venue_base_url=_VENUE_BASE,
        signer_base_url=_SIGNER_BASE,
        signer_internal_token=_TOKEN,
        market_id=2,
        db_ping=db_ping,
        client=httpx.Client(transport=httpx.MockTransport(handler)),
    )


def _all_healthy_handler(request: httpx.Request) -> httpx.Response:
    path = request.url.path
    if path == "/api/v1/orderBooks":
        return httpx.Response(200, json={"code": 200, "order_books": []})
    if path == "/api/v1/orderBookOrders":
        return httpx.Response(
            200, json={"code": 200, "asks": [{"price": "1"}], "bids": [{"price": "1"}]}
        )
    if path == "/readiness":
        return httpx.Response(200, json={"ready": True, "reason": None})
    return httpx.Response(404)


def test_probe_returns_all_paths_healthy():
    obs = _health(_all_healthy_handler, db_ping=lambda: True).probe(now=1.0)
    assert set(obs) == {"venue_rest", "venue_market_data", "signer", "database"}
    assert all(o.healthy for o in obs.values())
    assert all(o.critical is False for o in obs.values())


def test_probe_without_db_ping_omits_database_path():
    obs = _health(_all_healthy_handler).probe(now=1.0)
    assert set(obs) == {"venue_rest", "venue_market_data", "signer"}


def test_probe_marks_failures_unhealthy_and_does_not_raise():
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/readiness":
            return httpx.Response(200, json={"ready": True})
        # venue endpoints all fail
        return httpx.Response(500)

    obs = _health(handler).probe(now=1.0)
    assert obs["venue_rest"].healthy is False
    assert obs["venue_market_data"].healthy is False
    assert obs["signer"].healthy is True
    assert all(o.critical is False for o in obs.values())


def test_probe_db_ping_raising_is_unhealthy_not_raised():
    def db_ping():
        raise RuntimeError("db down")

    obs = _health(_all_healthy_handler, db_ping=db_ping).probe(now=1.0)
    assert obs["database"].healthy is False
    assert obs["database"].critical is False


def test_signer_ready_false_is_unhealthy_but_not_critical():
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/readiness":
            return httpx.Response(
                200,
                json={"ready": False, "reason": "LIGHTER_ROBINHOOD_VENUE_FACTS_UNVERIFIED"},
            )
        return _all_healthy_handler(request)

    obs = _health(handler).probe(now=1.0)
    assert obs["signer"].healthy is False
    assert obs["signer"].critical is False  # ordinary unavailability, NOT critical


def test_signer_credential_rejection_is_critical():
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/readiness":
            return httpx.Response(403, json={"detail": "unauthorized"})
        return _all_healthy_handler(request)

    obs = _health(handler).probe(now=1.0)
    assert obs["signer"].healthy is False
    assert obs["signer"].critical is True


def test_signer_integrity_reason_is_critical():
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/readiness":
            return httpx.Response(200, json={"ready": False, "reason": "custody_failure"})
        return _all_healthy_handler(request)

    obs = _health(handler).probe(now=1.0)
    assert obs["signer"].critical is True


def test_signer_transport_error_unhealthy_not_critical():
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/readiness":
            raise httpx.ConnectError("no route")
        return _all_healthy_handler(request)

    obs = _health(handler).probe(now=1.0)
    assert obs["signer"].healthy is False
    assert obs["signer"].critical is False


def test_recommended_path_groups_groups_venue_together():
    adapter = _health(_all_healthy_handler, db_ping=lambda: True)
    groups = adapter.recommended_path_groups()
    assert groups["venue_rest"] == groups["venue_market_data"] == "venue"
    assert groups["signer"] == "signer"
    assert groups["database"] == "database"
