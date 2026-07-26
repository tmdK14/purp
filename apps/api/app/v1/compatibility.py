"""Runtime protocol and SDK compatibility policy.

Phase 3 contract freeze: the runtime protocol is frozen at ``3.0`` with the
Purp SDK ``0.3.x`` series. There is exactly one supported pair; everything
else -- including the frozen-out Phase 2 protocol ``2.0`` and every unknown or
future version -- fails closed as ``UPGRADE_REQUIRED``. The policy is
default-deny, matching the Phase 2 philosophy: only an explicitly recognised
protocol/SDK pair is served.

The ``DEPRECATED`` state is retained in :class:`CompatibilityStatus` for
contract stability (it is published in the OpenAPI enum), but no pair maps to
it in Phase 3: the prior protocol is rejected outright rather than tolerated.

The supported versions are sourced from :mod:`app.config` so the readiness
fingerprint, the advertised capabilities, and this policy share a single source
of truth.
"""
from __future__ import annotations

from enum import StrEnum

from ..config import settings


class CompatibilityStatus(StrEnum):
    SUPPORTED = "SUPPORTED"
    DEPRECATED = "DEPRECATED"
    UPGRADE_REQUIRED = "UPGRADE_REQUIRED"


def _sdk_series_prefix(supported_sdk: str) -> str:
    """The ``MAJOR.MINOR.`` prefix that defines the accepted SDK series.

    ``0.3.0`` yields ``0.3.`` so every ``0.3.x`` patch is accepted, while a
    version outside the series (``0.2.9``, ``0.4.0``) is not.
    """
    head = supported_sdk.rsplit(".", 1)[0]
    return f"{head}."


def _sdk_is_supported(sdk: str) -> bool:
    supported = settings.runtime_sdk_supported
    return sdk == supported or sdk.startswith(_sdk_series_prefix(supported))


def evaluate_compatibility(protocol: str, sdk: str) -> CompatibilityStatus:
    if protocol == settings.runtime_protocol_supported and _sdk_is_supported(sdk):
        return CompatibilityStatus.SUPPORTED
    return CompatibilityStatus.UPGRADE_REQUIRED
