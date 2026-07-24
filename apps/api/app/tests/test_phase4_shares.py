"""Pure share math: price, mint, burn, and the documented rounding rules.

Every expectation here is hand-computed. Minting and burning use the exact
proportional ratio -- never the quantized display price -- and round down, so
rounding can only strand dust inside the vault.
"""
from __future__ import annotations

from decimal import Decimal as D

import pytest

from app.v1.errors import ErrorCode, V1Error
from app.v1.vaults.shares import payout_for_shares, share_price, shares_for_deposit


# --- share_price -----------------------------------------------------------


def test_empty_vault_price_is_one():
    assert share_price(D("0"), D("0")) == D("1")


def test_empty_vault_price_ignores_residual_dust():
    assert share_price(D("0.000000000000000001"), D("0")) == D("1")


def test_price_is_nav_over_shares():
    assert share_price(D("1080"), D("1000")) == D("1.08")


def test_price_quantizes_half_even_at_18dp():
    # 1000 / 3 = 333.33...; the 19th digit rounds half-even.
    assert share_price(D("1000"), D("3")) == D("333.333333333333333333")


def test_negative_nav_price_clamps_to_zero():
    assert share_price(D("-5"), D("100")) == D("0")


def test_zero_nav_with_shares_prices_at_zero():
    assert share_price(D("0"), D("100")) == D("0")


# --- shares_for_deposit ----------------------------------------------------


def test_first_deposit_mints_at_one():
    assert shares_for_deposit(D("1000"), D("0"), D("0")) == D("1000")


def test_first_deposit_into_dust_nav_still_mints_at_one():
    """After a full withdrawal, stranded dust must not distort the restart."""
    assert shares_for_deposit(D("1000"), D("0.000000000000000001"), D("0")) == D("1000")


def test_deposit_at_higher_price():
    # NAV 1080 over 1000 shares -> price 1.08; 540 deposit -> exactly 500 shares
    assert shares_for_deposit(D("540"), D("1080"), D("1000")) == D("500")


def test_deposit_at_lower_price():
    # NAV 900 over 1000 shares -> price 0.90; 450 deposit -> exactly 500 shares
    assert shares_for_deposit(D("450"), D("900"), D("1000")) == D("500")


def test_mint_rounds_down_in_vaults_favor():
    # NAV 3 over 1 share -> price 3; deposit 1 mints 1/3 truncated at 18 dp
    assert shares_for_deposit(D("1"), D("3"), D("1")) == D("0.333333333333333333")


def test_mint_uses_the_exact_ratio_not_the_display_price():
    # NAV 1000.000000000000000001 over 1000 shares: display price quantizes to
    # 1.000000000000000000, but the ratio mint must still use the exact NAV.
    minted = shares_for_deposit(D("100"), D("1000.000000000000000001"), D("1000"))
    assert minted == D("99.999999999999999999")


def test_zero_nav_with_shares_blocks_deposit():
    with pytest.raises(V1Error) as caught:
        shares_for_deposit(D("10"), D("0"), D("100"))
    assert caught.value.code == ErrorCode.VAULT_INSOLVENT


def test_negative_nav_with_shares_blocks_deposit():
    with pytest.raises(V1Error) as caught:
        shares_for_deposit(D("10"), D("-4"), D("100"))
    assert caught.value.code == ErrorCode.VAULT_INSOLVENT


def test_non_positive_amount_is_rejected():
    with pytest.raises(V1Error) as caught:
        shares_for_deposit(D("0"), D("0"), D("0"))
    assert caught.value.code == ErrorCode.VALIDATION_ERROR
    with pytest.raises(V1Error):
        shares_for_deposit(D("-1"), D("0"), D("0"))


# --- payout_for_shares -----------------------------------------------------


def test_full_withdrawal_pays_exact_nav():
    assert payout_for_shares(D("1000"), D("1080"), D("1000")) == D("1080")


def test_full_withdrawal_of_negative_nav_pays_zero():
    assert payout_for_shares(D("100"), D("-5"), D("100")) == D("0")


def test_partial_withdrawal_uses_the_exact_ratio_rounded_down():
    # 1 share of NAV 1 over 3 shares -> 0.333... truncated
    assert payout_for_shares(D("1"), D("1"), D("3")) == D("0.333333333333333333")


def test_partial_withdrawal_at_a_round_price():
    # 500 shares of NAV 1620 over 1500 shares -> price 1.08 -> 540 exactly
    assert payout_for_shares(D("500"), D("1620"), D("1500")) == D("540")


def test_zero_nav_burns_shares_for_zero():
    assert payout_for_shares(D("40"), D("0"), D("100")) == D("0")


def test_over_balance_burn_is_rejected():
    with pytest.raises(V1Error) as caught:
        payout_for_shares(D("101"), D("100"), D("100"))
    assert caught.value.code == ErrorCode.INSUFFICIENT_SHARES


def test_non_positive_shares_are_rejected():
    with pytest.raises(V1Error) as caught:
        payout_for_shares(D("0"), D("100"), D("100"))
    assert caught.value.code == ErrorCode.VALIDATION_ERROR


def test_burn_from_an_empty_vault_is_rejected():
    with pytest.raises(V1Error) as caught:
        payout_for_shares(D("1"), D("0"), D("0"))
    assert caught.value.code == ErrorCode.INSUFFICIENT_SHARES


# --- conservation ----------------------------------------------------------


def test_mint_then_burn_never_extracts_value():
    """A deposit immediately withdrawn can never exceed what was paid in."""
    nav = D("777.777777777777777777")
    shares = D("713.331313131313131313")
    amount = D("123.456789012345678901")
    minted = shares_for_deposit(amount, nav, shares)
    payout = payout_for_shares(
        minted, nav + amount, shares + minted
    )
    assert payout <= amount
