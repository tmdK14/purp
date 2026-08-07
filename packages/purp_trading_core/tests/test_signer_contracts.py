"""Closed signer request/decision contract tests (Plan 3)."""
from __future__ import annotations

from dataclasses import asdict, fields
from datetime import datetime, timedelta, timezone

import pytest

from purp_trading_core import RULESET_VERSION
from purp_trading_core.canonical import CanonicalOrderPayload, canonical_hash
from purp_trading_core.codes import RejectionCode
from purp_trading_core.signer_contracts import (
    CancelAllOrdersRequest,
    CancelOrderRequest,
    CreateLimitIocOrderRequest,
    SignerDecision,
    SignerRequest,
    UnknownSignerField,
    UnsupportedSignerOperation,
    parse_signer_request,
    signer_request_hash,
)

from decimal import Decimal
from typing import get_args

_ISSUED = datetime(2026, 8, 1, 12, 0, 0, tzinfo=timezone.utc)
_EXPIRES = _ISSUED + timedelta(seconds=30)


def _create_kwargs(**overrides):
    base = dict(
        request_id="req-1",
        correlation_id="corr-1",
        issued_at=_ISSUED,
        expires_at=_EXPIRES,
        agent_id="agent-1",
        subaccount_index=1,
        environment="testnet",
        policy_version=3,
        mandate_version=2,
        effective_risk_version=5,
        fencing_generation=7,
        market="ETH-USD",
        market_id=0,
        is_ask=False,
        reduce_only=False,
        quantity=Decimal("5000"),
        limit_price=Decimal("200500"),
        order_expiry_ms=1922000000000,
        expected_pre_position=Decimal("0"),
        max_post_position=Decimal("10000"),
        execution_mode="normal",
        slippage_ceiling_bps=Decimal("25"),
        client_order_index=1,
        nonce=1,
        api_key_index=2,
    )
    base.update(overrides)
    return base


def _cancel_kwargs(**overrides):
    base = dict(
        request_id="req-2",
        correlation_id="corr-2",
        issued_at=_ISSUED,
        expires_at=_EXPIRES,
        agent_id="agent-1",
        subaccount_index=1,
        environment="testnet",
        policy_version=3,
        fencing_generation=7,
        market_id=0,
        order_index=99,
        client_order_index=1,
        nonce=4,
        api_key_index=2,
    )
    base.update(overrides)
    return base


def _cancel_all_kwargs(**overrides):
    base = dict(
        request_id="req-3",
        correlation_id="corr-3",
        issued_at=_ISSUED,
        expires_at=_EXPIRES,
        agent_id="agent-1",
        subaccount_index=1,
        environment="testnet",
        policy_version=3,
        fencing_generation=7,
        market_id=None,
        nonce=6,
        api_key_index=2,
    )
    base.update(overrides)
    return base


def _to_payload(req) -> dict:
    payload = asdict(req)
    payload["kind"] = req.kind
    return payload


# --- round trips ---------------------------------------------------------


def test_create_order_round_trips():
    req = CreateLimitIocOrderRequest(**_create_kwargs())
    parsed = parse_signer_request(_to_payload(req))
    assert parsed == req
    assert isinstance(parsed, CreateLimitIocOrderRequest)


def test_cancel_order_round_trips():
    req = CancelOrderRequest(**_cancel_kwargs())
    parsed = parse_signer_request(_to_payload(req))
    assert parsed == req


def test_cancel_all_round_trips():
    req = CancelAllOrdersRequest(**_cancel_all_kwargs())
    parsed = parse_signer_request(_to_payload(req))
    assert parsed == req


# --- allowlist rejection -------------------------------------------------


def test_parse_rejects_unknown_kind():
    with pytest.raises(UnsupportedSignerOperation):
        parse_signer_request({"kind": "totally_unknown"})


def test_parse_rejects_missing_kind():
    with pytest.raises(UnsupportedSignerOperation):
        parse_signer_request(_create_kwargs())


def test_parse_rejects_unknown_field():
    payload = _to_payload(CreateLimitIocOrderRequest(**_create_kwargs()))
    payload["destination_address"] = "0xdeadbeef"
    with pytest.raises(UnknownSignerField):
        parse_signer_request(payload)


@pytest.mark.parametrize(
    "forbidden_kind",
    [
        "withdraw",
        "transfer",
        "change_api_key",
        "create_sub_account",
        "update_leverage",
        "mint_shares",
    ],
)
def test_parse_rejects_forbidden_operations(forbidden_kind):
    with pytest.raises(UnsupportedSignerOperation):
        parse_signer_request({"kind": forbidden_kind, "amount": "1000"})


# --- create-order validation --------------------------------------------


def test_create_rejects_float_quantity():
    with pytest.raises(TypeError):
        CreateLimitIocOrderRequest(**_create_kwargs(quantity=5000.0))


def test_create_rejects_naive_datetime():
    naive = datetime(2026, 8, 1, 12, 0, 0)
    with pytest.raises(ValueError):
        CreateLimitIocOrderRequest(
            **_create_kwargs(issued_at=naive, expires_at=naive + timedelta(seconds=30))
        )


def test_create_rejects_expiry_not_after_issued():
    with pytest.raises(ValueError):
        CreateLimitIocOrderRequest(**_create_kwargs(expires_at=_ISSUED))


def test_create_rejects_bad_environment():
    with pytest.raises(ValueError):
        CreateLimitIocOrderRequest(**_create_kwargs(environment="mainnetX"))


def test_to_canonical_order_fixes_limit_ioc_and_hash_matches():
    req = CreateLimitIocOrderRequest(**_create_kwargs())
    canonical = req.to_canonical_order()
    assert canonical.order_type == 0
    assert canonical.time_in_force == 0

    equivalent = CanonicalOrderPayload(
        market_id=0,
        client_order_index=1,
        base_amount_ticks=5000,
        price_ticks=200500,
        is_ask=False,
        order_type=0,
        time_in_force=0,
        reduce_only=False,
        order_expiry_ms=1922000000000,
        account_index=1,
        api_key_index=2,
        nonce=1,
        integrator_account_index=0,
        integrator_taker_fee=0,
        integrator_maker_fee=0,
        correlation_id="corr-1",
    )
    assert canonical_hash(canonical) == canonical_hash(equivalent)


# --- request hashing -----------------------------------------------------


def test_request_hash_is_field_order_independent():
    req = CreateLimitIocOrderRequest(**_create_kwargs())
    payload = _to_payload(req)
    reordered = dict(reversed(list(payload.items())))
    assert signer_request_hash(req) == signer_request_hash(
        parse_signer_request(reordered)
    )


def test_request_hash_changes_with_nonce_and_fencing():
    base = CreateLimitIocOrderRequest(**_create_kwargs())
    diff_nonce = CreateLimitIocOrderRequest(**_create_kwargs(nonce=999))
    diff_fencing = CreateLimitIocOrderRequest(**_create_kwargs(fencing_generation=999))
    assert signer_request_hash(base) != signer_request_hash(diff_nonce)
    assert signer_request_hash(base) != signer_request_hash(diff_fencing)


# --- decision sanitization ----------------------------------------------


def test_signed_decision_is_sanitized():
    decision = SignerDecision(
        request_id="req-1",
        decision="SIGNED",
        reject_code=None,
        venue_tx_hash="0xabc",
        client_order_index=1,
        acknowledgement_state="ACKNOWLEDGED",
        policy_version=3,
        ruleset_version=RULESET_VERSION,
        audit_ref="audit-1",
    )
    field_names = {f.name for f in fields(decision)}
    forbidden = {"signed_tx", "tx_info", "private_key", "dek", "read_token", "sdk_response", "raw"}
    assert field_names.isdisjoint(forbidden)


def test_rejected_decision_carries_code_and_no_tx_hash():
    decision = SignerDecision(
        request_id="req-1",
        decision="REJECTED",
        reject_code=RejectionCode.ACTION_PROHIBITED.value,
        venue_tx_hash=None,
        client_order_index=None,
        acknowledgement_state=None,
        policy_version=3,
        ruleset_version=RULESET_VERSION,
        audit_ref="audit-2",
    )
    assert decision.reject_code == "ACTION_PROHIBITED"
    assert decision.venue_tx_hash is None


def test_rejected_decision_requires_no_tx_hash():
    with pytest.raises(ValueError):
        SignerDecision(
            request_id="req-1",
            decision="REJECTED",
            reject_code=RejectionCode.ACTION_PROHIBITED.value,
            venue_tx_hash="0xabc",
            client_order_index=None,
            acknowledgement_state=None,
            policy_version=3,
            ruleset_version=RULESET_VERSION,
            audit_ref="audit-3",
        )


def test_signer_request_union_has_three_members():
    assert set(get_args(SignerRequest)) == {
        CreateLimitIocOrderRequest,
        CancelOrderRequest,
        CancelAllOrdersRequest,
    }
