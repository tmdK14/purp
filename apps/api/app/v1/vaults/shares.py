"""Pure share math with the vault's documented rounding rules.

The display share price is a quantized *observation* (``q``, half-even).
Minting and burning never use it: they use the exact proportional ratio and
round **down** (``q_down``), always in the vault's favor, so repeated
conversions cannot compound display rounding and rounding can only strand
dust inside the vault -- never mint value an investor could extract.

Edge states (all deliberate, all tested):

- Empty vault (``total_shares == 0``): price is defined as ``1.00`` regardless
  of residual dust NAV, and the first deposit mints ``amount`` shares.
- Full withdrawal: the last investor is paid the exact quantized NAV so no
  dust is left behind by the ratio truncation.
- Zero or negative NAV with shares outstanding: deposits are refused
  (``VAULT_INSOLVENT`` -- shares cannot be priced), withdrawals are permitted
  and pay zero (the burn is explicit, not an error).
"""
from __future__ import annotations

from decimal import Decimal

from ..errors import ErrorCode, V1Error
from ..money import div, mul, q, q_down


ZERO = q(Decimal(0))
ONE = q(Decimal(1))


def _invalid(message: str) -> V1Error:
    return V1Error(409, ErrorCode.VALIDATION_ERROR, message)


def share_price(nav: Decimal, total_shares: Decimal) -> Decimal:
    """The quantized display price. Never used for minting or burning."""
    total_shares = q(total_shares)
    if total_shares < 0:
        raise _invalid("total shares cannot be negative")
    if total_shares == 0:
        return ONE
    nav = q(nav)
    if nav <= 0:
        # A vault that lost everything (or more) prices at zero; the negative
        # part is never surfaced as a negative price.
        return ZERO
    return q(div(nav, total_shares))


def shares_for_deposit(amount: Decimal, nav: Decimal, total_shares: Decimal) -> Decimal:
    """Shares minted for ``amount``, by exact ratio, rounded down."""
    amount = q(amount)
    nav = q(nav)
    total_shares = q(total_shares)
    if amount <= 0:
        raise _invalid("deposit amount must be positive")
    if total_shares < 0:
        raise _invalid("total shares cannot be negative")
    if total_shares == 0:
        # First deposit (re-)initializes the vault at 1.00; residual dust NAV
        # from a previous full withdrawal accrues to the new depositor.
        return q_down(amount)
    if nav <= 0:
        raise V1Error(
            409,
            ErrorCode.VAULT_INSOLVENT,
            "Vault has no positive net asset value; shares cannot be priced",
        )
    return q_down(div(mul(amount, total_shares), nav))


def payout_for_shares(shares: Decimal, nav: Decimal, total_shares: Decimal) -> Decimal:
    """Paper USDC paid for burning ``shares``, by exact ratio, rounded down."""
    shares = q(shares)
    nav = q(nav)
    total_shares = q(total_shares)
    if shares <= 0:
        raise _invalid("share amount must be positive")
    if shares > total_shares:
        raise V1Error(
            409,
            ErrorCode.INSUFFICIENT_SHARES,
            "Share amount exceeds the outstanding supply",
        )
    if nav <= 0:
        # Burning into a worthless vault is allowed and pays nothing.
        return ZERO
    if shares == total_shares:
        # The last investor takes the exact NAV so truncation dust cannot be
        # stranded in an empty vault.
        return q(nav)
    return q_down(div(mul(shares, nav), total_shares))
