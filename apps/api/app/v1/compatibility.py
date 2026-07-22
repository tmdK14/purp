"""Runtime protocol and SDK compatibility policy."""
from __future__ import annotations

from enum import StrEnum


class CompatibilityStatus(StrEnum):
    SUPPORTED = "SUPPORTED"
    DEPRECATED = "DEPRECATED"
    UPGRADE_REQUIRED = "UPGRADE_REQUIRED"


def evaluate_compatibility(protocol: str, sdk: str) -> CompatibilityStatus:
    pair = (protocol, sdk)
    if pair == ("2.0", "0.2.0"):
        return CompatibilityStatus.SUPPORTED
    if pair == ("1.0", "0.2.0"):
        return CompatibilityStatus.DEPRECATED
    return CompatibilityStatus.UPGRADE_REQUIRED
