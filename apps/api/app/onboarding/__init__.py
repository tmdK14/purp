"""Operator onboarding control plane (Plan 6A, staging/testnet-only).

This package holds the service logic that provisions and inspects the
governance records which *gate* a live agent's ability to place real orders:
the owner Privy wallet association, the live-agent authorization chain
(ownership + subaccount bindings, an immutable risk mandate, and an ACTIVE
effective-risk authorization), and the split-custody Lighter API-key
registration preview / submission / reconciliation.

Everything here is fail-closed and testnet-only. Nothing in this package ever
enables order submission, generates real chain activity, sets venue facts, or
returns a secret: mutating operations write a sanitized, append-only audit
event and return dicts with masked addresses only. The thin private CLI in
``apps/api/scripts/onboarding_ctl.py`` gates on the staging environment and an
operator token before calling any of these functions.
"""
from __future__ import annotations

from . import service

__all__ = ["service"]
