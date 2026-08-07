"""Risk mandate validation and effective-limit calculation (Plan 3 Task 1).

Pure, Decimal-only. Both the API (early evaluation) and the isolated signer
(authoritative re-evaluation) call these functions, so the effective limit and
mandate validity are computed identically on both sides.

The **effective limit** is the minimum of every governing layer:

    effective = min(platform ceiling, venue ceiling, approved mandate,
                    deployed additional-risk authorization)

An increased approved ceiling is inert until additional risk is separately
*deployed*; a reduced ceiling binds immediately (see :func:`effective_after_increase`).
"""
from __future__ import annotations

from dataclasses import dataclass, fields
from decimal import Decimal

_RECOVERY_MODES = frozenset({"manual", "automatic"})

_DECIMAL_FIELDS = (
    "max_leverage",
    "max_position_notional_per_market",
    "max_total_deployed_margin",
    "max_single_order_notional",
    "daily_loss_halt",
    "max_drawdown",
    "normal_slippage_bps",
    "max_emergency_slippage_bps",
)


class MandateValidationError(ValueError):
    """Raised when a mandate specification is structurally invalid."""


@dataclass(frozen=True, slots=True)
class MandateSpec:
    """The user-approved risk mandate, mirroring ``RiskMandateVersion``.

    Decimal-only for every money/quantity/bps field; ``float`` is rejected at
    construction so it can never enter an enforcement path.
    """

    permitted_markets: tuple[str, ...]
    max_leverage: Decimal
    max_position_notional_per_market: Decimal
    max_total_deployed_margin: Decimal
    max_single_order_notional: Decimal
    max_open_positions: int
    daily_loss_halt: Decimal
    max_drawdown: Decimal
    normal_slippage_bps: Decimal
    max_emergency_slippage_bps: Decimal
    recovery_mode: str

    def __post_init__(self) -> None:
        for name in _DECIMAL_FIELDS:
            value = getattr(self, name)
            if isinstance(value, float):
                raise TypeError(f"{name} must be a decimal.Decimal, not float")
            if not isinstance(value, Decimal):
                raise TypeError(f"{name} must be a decimal.Decimal")


def validate_mandate(spec: MandateSpec) -> None:
    """Raise :class:`MandateValidationError` if the mandate is invalid."""
    if not spec.permitted_markets:
        raise MandateValidationError("permitted_markets must be non-empty")
    if any(not isinstance(m, str) or not m for m in spec.permitted_markets):
        raise MandateValidationError("every permitted market must be a non-empty string")
    if spec.max_leverage < Decimal(1):
        raise MandateValidationError("max_leverage must be >= 1")
    for name in (
        "max_position_notional_per_market", "max_total_deployed_margin",
        "max_single_order_notional", "daily_loss_halt", "max_drawdown",
        "normal_slippage_bps", "max_emergency_slippage_bps",
    ):
        if getattr(spec, name) < 0:
            raise MandateValidationError(f"{name} must be >= 0")
    if spec.max_emergency_slippage_bps < spec.normal_slippage_bps:
        raise MandateValidationError(
            "max_emergency_slippage_bps must be >= normal_slippage_bps"
        )
    if not isinstance(spec.max_open_positions, int) or isinstance(spec.max_open_positions, bool):
        raise MandateValidationError("max_open_positions must be an int")
    if spec.max_open_positions <= 0:
        raise MandateValidationError("max_open_positions must be > 0")
    if spec.recovery_mode not in _RECOVERY_MODES:
        raise MandateValidationError(
            f"recovery_mode must be one of {sorted(_RECOVERY_MODES)}"
        )


def _dec(name: str, value: Decimal | int | str) -> Decimal:
    if isinstance(value, float):
        raise TypeError(f"{name} must not be a float")
    d = value if isinstance(value, Decimal) else Decimal(str(value))
    if d < 0:
        raise ValueError(f"{name} must be >= 0")
    return d


def effective(
    *,
    approved: Decimal | int | str,
    authorized: Decimal | int | str,
    platform: Decimal | int | str,
    venue: Decimal | int | str,
) -> Decimal:
    """Return the effective limit = the minimum governing layer.

    ``effective = min(platform, venue, approved, authorized)``. The signer
    enforces THIS, never the approved ceiling alone.
    """
    return min(
        _dec("platform", platform),
        _dec("venue", venue),
        _dec("approved", approved),
        _dec("authorized", authorized),
    )


def effective_after_increase(
    *,
    previous: Decimal | int | str,
    approved: Decimal | int | str,
    deployed: bool,
) -> Decimal:
    """Effective limit after a mandate ceiling change.

    - A *higher* approved ceiling is inert until additional risk is deployed:
      until ``deployed`` is True, the effective limit stays at ``previous``.
    - A *lower* approved ceiling binds immediately: the effective limit is
      capped at ``approved`` regardless of ``deployed`` (reductions apply at
      once and never require a second authorization).
    """
    prev = _dec("previous", previous)
    appr = _dec("approved", approved)
    if appr <= prev:
        # Reduction (or no change): apply immediately.
        return appr
    # Increase: only once separately deployed.
    return appr if deployed else prev
