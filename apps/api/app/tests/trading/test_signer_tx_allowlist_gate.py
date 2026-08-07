"""Repo-wide release gate: the signer transaction allowlist stays closed.

If this fails, a new signer operation (or a leak of signing material into the
sanitized decision) has been introduced and must be reviewed as a
security-critical change before release.
"""
from __future__ import annotations

from dataclasses import fields, is_dataclass
from pathlib import Path
from typing import get_args

import purp_trading_core.signer_contracts as sc
from purp_trading_core.signer_contracts import (
    CancelAllOrdersRequest,
    CancelOrderRequest,
    CreateLimitIocOrderRequest,
    SignerRequest,
    _KIND_MAP,
)

_MODULE_PATH = Path(sc.__file__)

# Operations that must never be constructable through the signer contracts.
_FORBIDDEN_TOKENS = (
    "withdraw",
    "transfer",
    "change_api_key",
    "create_sub_account",
    "update_leverage",
    "update_margin",
    "mint_shares",
    "burn_shares",
    "stake",
    "approve_integrator",
    "modify_order",
)

_FORBIDDEN_FIELDS = {"private_key", "tx_info", "signed_tx", "dek", "read_token"}


def test_kind_map_is_exactly_the_three_allowed_operations():
    assert set(_KIND_MAP) == {
        "create_limit_ioc_order",
        "cancel_order",
        "cancel_all_orders",
    }


def test_signer_request_union_has_exactly_three_members():
    members = get_args(SignerRequest)
    assert set(members) == {
        CreateLimitIocOrderRequest,
        CancelOrderRequest,
        CancelAllOrdersRequest,
    }
    assert len(members) == 3


def test_source_never_mentions_forbidden_operations():
    source = _MODULE_PATH.read_text(encoding="utf-8").lower()
    present = [tok for tok in _FORBIDDEN_TOKENS if tok in source]
    assert not present, f"forbidden operation tokens present in signer source: {present}"


def test_no_dataclass_exposes_signing_material_fields():
    for name in dir(sc):
        obj = getattr(sc, name)
        if not is_dataclass(obj):
            continue
        field_names = {f.name for f in fields(obj)}
        leaked = field_names & _FORBIDDEN_FIELDS
        assert not leaked, f"{name} exposes signing-material fields: {leaked}"
