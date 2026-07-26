"""The reserved ``sys:`` idempotency-key namespace.

Every system-generated ``vault_transactions.idempotency_key`` is built here
and carries the ``sys:`` prefix; every client-supplied ``Idempotency-Key``
header is rejected if it begins with that prefix (case-insensitively, so the
namespace cannot be smuggled past the check by casing). The whole namespace
is reserved — not merely the shapes currently in use — so future internal
operations can mint keys without a new collision review.
"""
from __future__ import annotations


SYSTEM_KEY_PREFIX = "sys:"


def is_system_key(value: str) -> bool:
    """True when ``value`` claims the reserved namespace, however cased."""
    return value.lower().startswith(SYSTEM_KEY_PREFIX)


def fee_settlement_key(period_key: str) -> str:
    """Transaction key for settling one fee period."""
    return f"{SYSTEM_KEY_PREFIX}fee:{period_key}"


def fee_reversal_key(accrual_id: int) -> str:
    """Transaction key for reversing one settled accrual."""
    return f"{SYSTEM_KEY_PREFIX}reversal:{accrual_id}"
