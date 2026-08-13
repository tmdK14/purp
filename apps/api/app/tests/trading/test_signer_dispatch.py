"""Tests for the testnet-only API -> private-signer dispatch client (Plan 6A).

The signer is simulated with :class:`httpx.MockTransport` (no real network). Every
signer response maps to a DISTINCT typed state and NONE is a simulated fill. The
local guards (testnet-only, operation allowlist, fail-closed) are proven to run
BEFORE any byte is transmitted, and the internal token is proven to be sent yet to
never leak into any result, exception, or repr.
"""
from __future__ import annotations

import asyncio
import inspect
from datetime import datetime, timezone
from decimal import Decimal

import httpx
import pytest
from pydantic import SecretStr

from app.trading.domain.states import OrderState
from app.trading.execution.signer_dispatch import (
    SignerAccountBinding,
    SignerDispatchClient,
    SignerDispatchState,
    SignerOperationNotAllowed,
    SignerRequestRejected,
    SignerTestnetGuardError,
    assert_operation_allowed,
)
from app.trading.ports.execution import OrderIntent

_FUTURE = datetime(2030, 1, 1, tzinfo=timezone.utc)
_TOKEN = "s3cr3t-internal-token-value"


# --------------------------------------------------------------------------- #
# Fixtures / helpers
# --------------------------------------------------------------------------- #
class _Settings:
    """Minimal duck-typed settings object (avoids constructing the full app
    Settings, and lets each test choose environment / url / token).

    The mainnet-arming attributes default to the UNARMED sentinels so an
    unqualified ``lighter_environment='mainnet'`` is refused by the shared
    environment gate; a fully-armed mainnet deployment sets all four explicitly.
    """

    def __init__(
        self,
        *,
        lighter_environment: str = "testnet",
        signer_base_url: str = "http://signer.internal:8000",
        signer_internal_token: str = _TOKEN,
        signer_request_ttl_ms: int = 15000,
        environment: str = "development",
        live_submission_enabled: bool = False,
        mainnet_account_index: int = -1,
        mainnet_api_key_index: int = -1,
    ) -> None:
        self.lighter_environment = lighter_environment
        self.signer_base_url = signer_base_url
        self.signer_internal_token = SecretStr(signer_internal_token)
        self.signer_request_ttl_ms = signer_request_ttl_ms
        self.environment = environment
        self.live_submission_enabled = live_submission_enabled
        self.mainnet_account_index = mainnet_account_index
        self.mainnet_api_key_index = mainnet_api_key_index


def _armed_mainnet_settings(**overrides) -> "_Settings":
    """A fully-armed production/mainnet deployment: production identity, mainnet
    venue, live switch on, and both indices resolved (>= 0)."""
    params = dict(
        lighter_environment="mainnet",
        environment="production",
        live_submission_enabled=True,
        mainnet_account_index=0,
        mainnet_api_key_index=3,
    )
    params.update(overrides)
    return _Settings(**params)


def _binding(**overrides) -> SignerAccountBinding:
    params = dict(
        agent_id=7,
        lighter_account_index=42,
        api_key_index=1,
        market_id=100,
        market_symbol="ETH-PERP",
    )
    params.update(overrides)
    return SignerAccountBinding(**params)


def _intent(**overrides) -> OrderIntent:
    params = {
        "user_id": "u1",
        "agent_id": "a1",
        "subaccount_ref": "sub-1",
        "strategy_version": "sv1",
        "mandate_version": "mv1",
        "effective_risk_version": "rv1",
        "market": "ETH-PERP",
        "side": "buy",
        "order_type": "marketable_limit",
        "reduce_only": False,
        "quantity": Decimal("1"),
        "limit_price": Decimal("100"),
        "slippage_bps": Decimal("5"),
        "expected_pre_position": Decimal("0"),
        "max_post_position": Decimal("10"),
        "expires_at": _FUTURE,
        "idempotency_key": "idem-1",
        "correlation_id": "corr-1",
    }
    params.update(overrides)
    return OrderIntent(**params)  # type: ignore[arg-type]


def _make_client(handler, *, settings: _Settings | None = None, fencing: int = 5):
    """Build a client whose httpx.AsyncClient is backed by a MockTransport that
    records every request it is asked to send in ``requests``."""
    requests: list[httpx.Request] = []

    def _recording(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return handler(request)

    transport = httpx.MockTransport(_recording)
    http_client = httpx.AsyncClient(transport=transport)
    client = SignerDispatchClient(
        http_client=http_client,
        binding=_binding(),
        fencing_token_provider=lambda: fencing,
        settings=settings or _Settings(),
        now_ms=lambda: 1_000_000,
    )
    return client, http_client, requests


async def _run_submit(client, http_client, intent):
    try:
        return await client.submit(intent)
    finally:
        await http_client.aclose()


def _submit(handler, *, settings: _Settings | None = None, intent: OrderIntent | None = None):
    client, http_client, requests = _make_client(handler, settings=settings)
    result = asyncio.run(_run_submit(client, http_client, intent or _intent()))
    return result, requests


# --------------------------------------------------------------------------- #
# Testnet-only guard
# --------------------------------------------------------------------------- #
def test_mainnet_is_refused_before_any_request() -> None:
    def _handler(request):  # pragma: no cover - must never be called
        raise AssertionError("mainnet must not contact the signer")

    client, http_client, requests = _make_client(
        _handler, settings=_Settings(lighter_environment="mainnet")
    )
    with pytest.raises(SignerTestnetGuardError):
        asyncio.run(_run_submit(client, http_client, _intent()))
    assert requests == []


def test_unknown_environment_is_refused() -> None:
    def _handler(request):  # pragma: no cover
        raise AssertionError("non-testnet must not contact the signer")

    client, http_client, requests = _make_client(
        _handler, settings=_Settings(lighter_environment="staging")
    )
    with pytest.raises(SignerTestnetGuardError):
        asyncio.run(_run_submit(client, http_client, _intent()))
    assert requests == []


def test_partially_armed_mainnet_is_refused_before_any_request() -> None:
    """Every arming condition is necessary: dropping any single one refuses the
    dispatch (and never contacts the signer)."""
    for override in (
        {"environment": "development"},
        {"live_submission_enabled": False},
        {"mainnet_account_index": -1},
        {"mainnet_api_key_index": -1},
    ):
        def _handler(request):  # pragma: no cover - must never be called
            raise AssertionError("partially-armed mainnet must not contact the signer")

        client, http_client, requests = _make_client(
            _handler, settings=_armed_mainnet_settings(**override)
        )
        with pytest.raises(SignerTestnetGuardError):
            asyncio.run(_run_submit(client, http_client, _intent()))
        assert requests == []


def test_fully_armed_mainnet_dispatches_with_mainnet_environment_body() -> None:
    """A completely-armed production/mainnet deployment IS dispatchable: the gate
    permits it and the wire body carries environment='mainnet'. No real network --
    the signer is a MockTransport."""
    captured: dict = {}

    def _handler(request):
        import json

        captured.update(json.loads(request.content))
        return httpx.Response(200, json={"venue_order_id": "V-MAIN"})

    result, requests = _submit(_handler, settings=_armed_mainnet_settings())
    assert result.state is SignerDispatchState.ACKNOWLEDGED
    assert result.venue_order_id == "V-MAIN"
    assert len(requests) == 1
    assert captured["environment"] == "mainnet"


# --------------------------------------------------------------------------- #
# Happy path
# --------------------------------------------------------------------------- #
def test_happy_path_2xx_returns_typed_success_with_venue_id() -> None:
    def _handler(request):
        return httpx.Response(200, json={"venue_order_id": "V-777"})

    result, requests = _submit(_handler)
    assert result.state is SignerDispatchState.ACKNOWLEDGED
    assert result.is_success is True
    assert result.venue_order_id == "V-777"
    assert result.order_state is OrderState.ACKNOWLEDGED
    # Acknowledgement is syntactic acceptance, NOT a fill.
    assert result.order_state is not OrderState.FILLED
    assert result.requires_reconciliation is False
    assert len(requests) == 1


def test_2xx_without_venue_id_forces_reconciliation() -> None:
    def _handler(request):
        return httpx.Response(200, json={"status": "accepted"})

    result, _ = _submit(_handler)
    assert result.state is SignerDispatchState.ACKNOWLEDGED
    assert result.venue_order_id is None
    assert result.requires_reconciliation is True


# --------------------------------------------------------------------------- #
# 503 variants -> UNAVAILABLE / BLOCKED / DISABLED (each distinct)
# --------------------------------------------------------------------------- #
def test_503_no_api_key_maps_to_unavailable() -> None:
    def _handler(request):
        return httpx.Response(503, json={"detail": "no api key configured for agent"})

    result, _ = _submit(_handler)
    assert result.state is SignerDispatchState.UNAVAILABLE
    assert result.order_state is None
    assert result.reason == "no_api_key"


def test_503_venue_facts_unverified_maps_to_blocked() -> None:
    def _handler(request):
        return httpx.Response(
            503, json={"detail": "LIGHTER_ROBINHOOD_VENUE_FACTS_UNVERIFIED"}
        )

    result, _ = _submit(_handler)
    assert result.state is SignerDispatchState.BLOCKED
    assert result.order_state is None
    assert result.reason == "venue_facts_unverified"


def test_503_submission_disabled_maps_to_disabled() -> None:
    def _handler(request):
        return httpx.Response(503, json={"detail": "signer not wired (facts unverified)"})

    result, _ = _submit(_handler)
    # "not wired" must win over the parenthetical "unverified": this is DISABLED,
    # not BLOCKED.
    assert result.state is SignerDispatchState.DISABLED
    assert result.reason == "submission_disabled"


# --------------------------------------------------------------------------- #
# 403 -> DENIED
# --------------------------------------------------------------------------- #
def test_403_maps_to_denied() -> None:
    def _handler(request):
        return httpx.Response(403, json={"detail": "environment must be testnet"})

    result, _ = _submit(_handler)
    assert result.state is SignerDispatchState.DENIED
    assert result.order_state is None


# --------------------------------------------------------------------------- #
# 409 replay -> idempotent (no resubmit)
# --------------------------------------------------------------------------- #
def test_409_replay_is_idempotent_no_second_submit() -> None:
    def _handler(request):
        return httpx.Response(409, json={"detail": "replayed idempotency_key"})

    result, requests = _submit(_handler)
    assert result.state is SignerDispatchState.REPLAY
    # Resolve via reconciliation; never fabricate a fill.
    assert result.order_state is OrderState.UNKNOWN
    assert result.requires_reconciliation is True
    assert result.order_state is not OrderState.FILLED
    # Exactly one transmission occurred -- no double-submit.
    assert len(requests) == 1


# --------------------------------------------------------------------------- #
# transport error / timeout / 5xx -> UNKNOWN
# --------------------------------------------------------------------------- #
def test_transport_error_maps_to_unknown() -> None:
    def _handler(request):
        raise httpx.ConnectError("connection refused", request=request)

    result, _ = _submit(_handler)
    assert result.state is SignerDispatchState.UNKNOWN
    assert result.order_state is OrderState.UNKNOWN
    assert result.requires_reconciliation is True
    assert result.order_state is not OrderState.FILLED


def test_timeout_maps_to_unknown() -> None:
    def _handler(request):
        raise httpx.ReadTimeout("timed out", request=request)

    result, _ = _submit(_handler)
    assert result.state is SignerDispatchState.UNKNOWN
    assert result.requires_reconciliation is True


def test_5xx_maps_to_unknown() -> None:
    def _handler(request):
        return httpx.Response(500, text="internal error")

    result, _ = _submit(_handler)
    assert result.state is SignerDispatchState.UNKNOWN
    assert result.requires_reconciliation is True


def test_400_bad_request_raises_request_rejected_no_fill() -> None:
    def _handler(request):
        return httpx.Response(400, json={"detail": "request expired or missing expiry"})

    client, http_client, _ = _make_client(_handler)
    with pytest.raises(SignerRequestRejected) as exc:
        asyncio.run(_run_submit(client, http_client, _intent()))
    assert exc.value.status_code == 400


# --------------------------------------------------------------------------- #
# Fail closed: no url / token -> DISABLED (never simulate)
# --------------------------------------------------------------------------- #
def test_missing_base_url_is_disabled_without_calling_transport() -> None:
    def _handler(request):  # pragma: no cover - must not be called
        raise AssertionError("unconfigured client must not contact the signer")

    client, http_client, requests = _make_client(
        _handler, settings=_Settings(signer_base_url="")
    )
    result = asyncio.run(_run_submit(client, http_client, _intent()))
    assert result.state is SignerDispatchState.DISABLED
    assert result.reason == "signer_not_configured"
    assert requests == []


def test_missing_token_is_disabled_without_calling_transport() -> None:
    def _handler(request):  # pragma: no cover - must not be called
        raise AssertionError("unconfigured client must not contact the signer")

    client, http_client, requests = _make_client(
        _handler, settings=_Settings(signer_internal_token="")
    )
    result = asyncio.run(_run_submit(client, http_client, _intent()))
    assert result.state is SignerDispatchState.DISABLED
    assert requests == []


# --------------------------------------------------------------------------- #
# Operation allowlist -- rejects forbidden ops LOCALLY, before any HTTP call
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize(
    "operation",
    ["withdraw", "transfer", "sign_bytes", "generic_sdk_call", "modify_order", "cancel_all_orders"],
)
def test_forbidden_operation_rejected_before_any_http(operation) -> None:
    def _handler(request):  # pragma: no cover - must not be called
        raise AssertionError(f"forbidden op {operation!r} must not reach the signer")

    client, http_client, requests = _make_client(_handler)

    async def _go():
        try:
            with pytest.raises(SignerOperationNotAllowed):
                await client.dispatch(
                    operation=operation,
                    payload={"market": "ETH-PERP"},
                    idempotency_key="k",
                )
        finally:
            await http_client.aclose()

    asyncio.run(_go())
    # The mock transport was NEVER called.
    assert requests == []


def test_assert_operation_allowed_permits_only_create_and_cancel() -> None:
    assert assert_operation_allowed("create_order") == "create_order"
    assert assert_operation_allowed("cancel_order") == "cancel_order"
    for bad in ("withdraw", "transfer", "sign_bytes", "modify_order", "cancel_all_orders", "nope"):
        with pytest.raises(SignerOperationNotAllowed):
            assert_operation_allowed(bad)


# --------------------------------------------------------------------------- #
# Idempotency key is stable across retries of the same order
# --------------------------------------------------------------------------- #
def test_idempotency_key_stable_across_retries_same_order() -> None:
    bodies: list[dict] = []

    def _handler(request):
        import json

        bodies.append(json.loads(request.content))
        return httpx.Response(200, json={"venue_order_id": "V-1"})

    intent = _intent()

    async def _go():
        client, http_client, _ = _make_client(_handler)
        try:
            await client.submit(intent)
            await client.submit(intent)
        finally:
            await http_client.aclose()

    asyncio.run(_go())
    assert len(bodies) == 2
    # Idempotency key derives from the order (stable), NOT random.
    assert bodies[0]["idempotency_key"] == bodies[1]["idempotency_key"]
    assert bodies[0]["idempotency_key"] == "create_order:42:idem-1"
    # request_id, by contrast, is a fresh uuid4 per attempt.
    assert bodies[0]["request_id"] != bodies[1]["request_id"]


def test_idempotency_key_differs_by_order() -> None:
    bodies: list[dict] = []

    def _handler(request):
        import json

        bodies.append(json.loads(request.content))
        return httpx.Response(200, json={"venue_order_id": "V-1"})

    async def _go():
        client, http_client, _ = _make_client(_handler)
        try:
            await client.submit(_intent(idempotency_key="idem-A"))
            await client.submit(_intent(idempotency_key="idem-B"))
        finally:
            await http_client.aclose()

    asyncio.run(_go())
    assert bodies[0]["idempotency_key"] != bodies[1]["idempotency_key"]


# --------------------------------------------------------------------------- #
# Request shape / expiry / fencing
# --------------------------------------------------------------------------- #
def test_request_carries_binding_fencing_and_short_expiry() -> None:
    captured: dict = {}

    def _handler(request):
        import json

        captured.update(json.loads(request.content))
        return httpx.Response(200, json={"venue_order_id": "V-1"})

    _submit(_handler)
    assert captured["operation"] == "create_order"
    assert captured["environment"] == "testnet"
    assert captured["agent_id"] == 7
    assert captured["lighter_account_index"] == 42
    assert captured["api_key_index"] == 1
    assert captured["market_id"] == 100
    assert captured["fencing_token"] == 5
    # expires_at_ms = injected now (1_000_000) + ttl (15_000).
    assert captured["expires_at_ms"] == 1_000_000 + 15_000


# --------------------------------------------------------------------------- #
# Secret handling: token sent, never leaked
# --------------------------------------------------------------------------- #
def test_internal_token_is_sent_in_header() -> None:
    seen: dict = {}

    def _handler(request):
        seen["token"] = request.headers.get("x-internal-token")
        return httpx.Response(200, json={"venue_order_id": "V-1"})

    _submit(_handler)
    assert seen["token"] == _TOKEN


def test_token_never_appears_in_result_or_repr() -> None:
    def _handler(request):
        return httpx.Response(200, json={"venue_order_id": "V-1"})

    client, http_client, _ = _make_client(_handler)
    result = asyncio.run(_run_submit(client, http_client, _intent()))
    assert _TOKEN not in repr(client)
    assert _TOKEN not in repr(result)
    assert _TOKEN not in str(result)


def test_token_never_appears_in_raised_errors() -> None:
    # Testnet guard error.
    client, http_client, _ = _make_client(
        lambda r: httpx.Response(200), settings=_Settings(lighter_environment="mainnet")
    )
    with pytest.raises(SignerTestnetGuardError) as exc:
        asyncio.run(_run_submit(client, http_client, _intent()))
    assert _TOKEN not in str(exc.value)
    assert _TOKEN not in repr(exc.value)

    # Operation-not-allowed error.
    with pytest.raises(SignerOperationNotAllowed) as exc2:
        assert_operation_allowed("withdraw")
    assert _TOKEN not in str(exc2.value)


# --------------------------------------------------------------------------- #
# All operational states are distinct (no simulated fill anywhere)
# --------------------------------------------------------------------------- #
def test_all_states_are_distinct_and_none_is_a_fill() -> None:
    states = list(SignerDispatchState)
    assert len(states) == len(set(states))
    assert "FILLED" not in {s.value for s in states}


def test_conforms_to_live_execution_port_shape() -> None:
    client, http_client, _ = _make_client(lambda r: httpx.Response(200))
    try:
        assert hasattr(client, "submit")
        assert hasattr(client, "cancel")
        assert inspect.iscoroutinefunction(client.submit)
        assert inspect.iscoroutinefunction(client.cancel)
    finally:
        asyncio.run(http_client.aclose())


def test_dispatch_payload_carries_the_allocated_client_order_index():
    """The venue must record the SAME client_order_index we persisted.

    Reconciliation joins local orders to venue orders on exactly this field.
    While it was omitted the signer derived its own from a correlation-id hash,
    so local ids (1, 2, 3...) and venue ids (167314693168120, ...) never
    overlapped: reconciliation ran to completion and silently matched nothing.
    """
    client, _http, _reqs = _make_client(lambda r: httpx.Response(200, json={}))
    payload = client._order_payload(_intent(client_order_index=4242))
    assert payload["client_order_index"] == 4242


def test_dispatch_payload_omits_client_order_index_when_unallocated():
    """No index allocated -> send no key, letting the signer derive one, rather
    than sending a null the venue would reject."""
    client, _http, _reqs = _make_client(lambda r: httpx.Response(200, json={}))
    assert "client_order_index" not in client._order_payload(_intent())
