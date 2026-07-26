"""Phase 3 deterministic risk rules.

Each rule is a pure function of ``(RiskContext, IntentPlan)``. Every test states
only what it varies through the ``context_factory`` / ``plan_factory`` helpers;
the defaults are deliberately permissive so an unrelated rule never fails a test
about a different rule. Every rule is exercised on both its passing and its
rejecting branch with the exact ``RiskRejectionCode`` asserted.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from decimal import Decimal
from types import SimpleNamespace

import pytest

from app import models as _legacy_models  # noqa: F401 - registers strategy_agents
from app.v1.execution.model import BookQuote
from app.v1.models import Position, VaultRiskLimits, VaultRiskState
from app.v1.money import q
from app.v1.risk.codes import RiskRejectionCode
from app.v1.risk.rules import (
    PASS,
    RULES,
    IntentPlan,
    RuleResult,
    rule_action_side_valid,
    rule_agent_not_paused,
    rule_close_only,
    rule_cooldown,
    rule_daily_loss,
    rule_deployment_running,
    rule_drawdown,
    rule_idempotency_valid,
    rule_key_authenticated,
    rule_market_allowed,
    rule_market_data_fresh,
    rule_max_leverage,
    rule_max_market_exposure,
    rule_max_order_notional,
    rule_max_position,
    rule_max_total_exposure,
    rule_nav_available,
    rule_order_type_allowed,
    rule_positions_available,
    rule_rate_limit,
    rule_schema_valid,
    rule_scope_present,
    rule_slippage_within_limit,
    rule_sufficient_collateral,
    rule_vault_not_paused,
)


NOW = datetime(2026, 7, 23, 12, 0, 0, tzinfo=timezone.utc)

_NESTED = ("limits", "state", "principal", "deployment", "agent", "vault")


def _limits(**over) -> VaultRiskLimits:
    defaults = dict(
        vault_id=1,
        max_leverage=Decimal("100"),      # generous, so leverage never bites by default
        max_position_notional=Decimal("0"),
        max_position_pct_nav=Decimal("0"),
        max_total_exposure_pct_nav=Decimal("0"),
        max_market_exposure_pct_nav=Decimal("0"),
        max_daily_loss_pct=Decimal("0"),
        max_drawdown_pct=Decimal("0"),
        max_order_notional=Decimal("0"),
        max_orders_per_minute=0,
        max_slippage_bps=0,
        minimum_liquidity=Decimal("0"),
        allowed_markets=[],
        allowed_order_types=[],
        cooldown_seconds=0,
        close_only=False,
    )
    defaults.update(over)
    return VaultRiskLimits(**defaults)


def _state(**over) -> VaultRiskState:
    defaults = dict(
        vault_id=1,
        close_only=False,
        close_only_reason="",
        day_start_nav=Decimal("0"),
        peak_nav=Decimal("0"),
        last_intent_at=None,
        state_version=0,
    )
    defaults.update(over)
    return VaultRiskState(**defaults)


def _liquid_book(volume: Decimal = Decimal("1000000")) -> BookQuote:
    return BookQuote(
        bid=Decimal("99.9"),
        ask=Decimal("100.1"),
        mark=Decimal("100"),
        recent_volume=volume,
        synthetic=False,
    )


@pytest.fixture()
def context_factory():
    def build(**kwargs):
        nested: dict[str, dict] = {prefix: {} for prefix in _NESTED}
        top: dict = {}
        for key, value in kwargs.items():
            if "__" in key:
                prefix, field = key.split("__", 1)
                nested[prefix][field] = value
            else:
                top[key] = value

        limits = _limits(**nested["limits"])
        state = _state(**nested["state"])
        principal = SimpleNamespace(
            **{"scopes": frozenset({"orders:write"}), **nested["principal"]}
        )
        deployment = SimpleNamespace(**{"status": "running", **nested["deployment"]})
        agent = SimpleNamespace(**{"status": "paper", **nested["agent"]})
        vault = SimpleNamespace(**{"status": "active", **nested["vault"]})

        defaults = dict(
            principal=principal,
            deployment=deployment,
            agent=agent,
            vault=vault,
            limits=limits,
            state=state,
            nav=Decimal("10000"),
            cash_balance=Decimal("10000"),
            positions={},
            market=_liquid_book(),
            market_freshness_seconds=5,
            market_is_stale=False,
            day_start_nav=Decimal("0"),
            peak_nav=Decimal("0"),
            recent_order_count=0,
            last_intent_at=None,
            now=NOW,
        )
        defaults.update(top)
        return SimpleNamespace(**defaults)

    return build


@pytest.fixture()
def plan_factory():
    def build(**over):
        defaults = dict(
            market="BTC-PERP",
            action="open",
            side="long",
            order_type="market",
            quantity=Decimal("1"),
            notional=Decimal("100"),
            limit_price=None,
            reduce_only=False,
            time_in_force="gtc",
            is_risk_increasing=True,
            now=NOW,
        )
        defaults.update(over)
        return IntentPlan(**defaults)

    return build


def _position(market: str, quantity: str, mark: str) -> Position:
    return Position(
        vault_id=1,
        agent_id=1,
        market=market,
        side="long",
        quantity=Decimal(quantity),
        mark_price=Decimal(mark),
        status="open",
    )


# --- structural / registry ------------------------------------------------


def test_rules_tuple_is_ordered_and_complete():
    names = [name for name, _ in RULES]
    assert names == [
        "rule_schema_valid",
        "rule_key_authenticated",
        "rule_scope_present",
        "rule_deployment_running",
        "rule_agent_not_paused",
        "rule_vault_not_paused",
        "rule_idempotency_valid",
        "rule_rate_limit",
        "rule_market_data_fresh",
        "rule_market_allowed",
        "rule_order_type_allowed",
        "rule_action_side_valid",
        "rule_nav_available",
        "rule_positions_available",
        "rule_max_order_notional",
        "rule_max_position",
        "rule_max_market_exposure",
        "rule_max_total_exposure",
        "rule_max_leverage",
        "rule_sufficient_collateral",
        "rule_daily_loss",
        "rule_drawdown",
        "rule_slippage_within_limit",
        "rule_cooldown",
        "rule_close_only",
    ]
    assert len(RULES) == 25


def test_pass_is_a_shared_passing_result():
    assert PASS.passed is True
    assert PASS.code is None
    assert isinstance(PASS, RuleResult)


# --- 1: schema ------------------------------------------------------------


def test_rule_schema_valid_passes_well_formed(context_factory, plan_factory):
    assert rule_schema_valid(context_factory(), plan_factory()) == PASS


def test_rule_schema_valid_rejects_nonpositive_quantity(context_factory, plan_factory):
    result = rule_schema_valid(context_factory(), plan_factory(quantity=Decimal("0")))
    assert result.passed is False
    assert result.code is RiskRejectionCode.INVALID_ORDER


def test_rule_schema_valid_rejects_limit_without_price(context_factory, plan_factory):
    plan = plan_factory(order_type="limit", limit_price=None)
    result = rule_schema_valid(context_factory(), plan)
    assert result.passed is False
    assert result.code is RiskRejectionCode.INVALID_ORDER


# --- 2: key authenticated -------------------------------------------------


def test_rule_key_authenticated_passes_with_principal(context_factory, plan_factory):
    assert rule_key_authenticated(context_factory(), plan_factory()) == PASS


def test_rule_key_authenticated_rejects_without_principal(context_factory, plan_factory):
    result = rule_key_authenticated(context_factory(principal=None), plan_factory())
    assert result.passed is False
    assert result.code is RiskRejectionCode.INVALID_ORDER


# --- 3: scope present -----------------------------------------------------


def test_rule_scope_present_passes_with_write_scope(context_factory, plan_factory):
    assert rule_scope_present(context_factory(), plan_factory()) == PASS


def test_rule_scope_present_rejects_without_write_scope(context_factory, plan_factory):
    context = context_factory(principal__scopes=frozenset({"orders:read"}))
    result = rule_scope_present(context, plan_factory())
    assert result.passed is False
    assert result.code is RiskRejectionCode.INVALID_ORDER


# --- 4: deployment running ------------------------------------------------


def test_rule_deployment_running_passes_when_running(context_factory, plan_factory):
    assert rule_deployment_running(context_factory(), plan_factory()) == PASS


def test_rule_deployment_running_rejects_when_stopped(context_factory, plan_factory):
    result = rule_deployment_running(
        context_factory(deployment__status="stopped"), plan_factory()
    )
    assert result.passed is False
    assert result.code is RiskRejectionCode.DEPLOYMENT_NOT_RUNNING


# --- 5: agent not paused --------------------------------------------------


def test_rule_agent_not_paused_passes(context_factory, plan_factory):
    assert rule_agent_not_paused(context_factory(), plan_factory()) == PASS


def test_rule_agent_not_paused_rejects_when_paused(context_factory, plan_factory):
    result = rule_agent_not_paused(context_factory(agent__status="paused"), plan_factory())
    assert result.passed is False
    assert result.code is RiskRejectionCode.AGENT_PAUSED


# --- 6: vault not paused --------------------------------------------------


def test_rule_vault_not_paused_passes(context_factory, plan_factory):
    assert rule_vault_not_paused(context_factory(), plan_factory()) == PASS


def test_rule_vault_not_paused_rejects_when_paused(context_factory, plan_factory):
    result = rule_vault_not_paused(context_factory(vault__status="paused"), plan_factory())
    assert result.passed is False
    assert result.code is RiskRejectionCode.VAULT_PAUSED


# --- 7: idempotency -------------------------------------------------------


def test_rule_idempotency_valid_passes_for_distinct_instant(context_factory, plan_factory):
    context = context_factory(last_intent_at=NOW - timedelta(seconds=30))
    assert rule_idempotency_valid(context, plan_factory()) == PASS


def test_rule_idempotency_valid_rejects_replayed_instant(context_factory, plan_factory):
    context = context_factory(last_intent_at=NOW)
    result = rule_idempotency_valid(context, plan_factory(now=NOW))
    assert result.passed is False
    assert result.code is RiskRejectionCode.DUPLICATE_INTENT


# --- 8: rate limit --------------------------------------------------------


def test_rule_rate_limit_passes_below_limit(context_factory, plan_factory):
    context = context_factory(limits__max_orders_per_minute=10, recent_order_count=4)
    assert rule_rate_limit(context, plan_factory()) == PASS


def test_rule_rate_limit_rejects_at_or_above_limit(context_factory, plan_factory):
    context = context_factory(limits__max_orders_per_minute=5, recent_order_count=5)
    result = rule_rate_limit(context, plan_factory())
    assert result.passed is False
    assert result.code is RiskRejectionCode.RATE_LIMIT
    assert result.limit_value == q(Decimal("5"))
    assert result.requested_value == q(Decimal("6"))


def test_rule_rate_limit_zero_is_unconfigured(context_factory, plan_factory):
    context = context_factory(limits__max_orders_per_minute=0, recent_order_count=999)
    assert rule_rate_limit(context, plan_factory()) == PASS


# --- 9: market data fresh -------------------------------------------------


def test_rule_market_data_fresh_passes_when_fresh(context_factory, plan_factory):
    assert rule_market_data_fresh(context_factory(), plan_factory()) == PASS


def test_rule_market_data_fresh_rejects_when_stale(context_factory, plan_factory):
    result = rule_market_data_fresh(context_factory(market_is_stale=True), plan_factory())
    assert result.passed is False
    assert result.code is RiskRejectionCode.STALE_MARKET_DATA


# --- 10: market allowed ---------------------------------------------------


def test_rule_market_allowed_passes_when_listed(context_factory, plan_factory):
    context = context_factory(limits__allowed_markets=["BTC-PERP", "ETH-PERP"])
    assert rule_market_allowed(context, plan_factory(market="BTC-PERP")) == PASS


def test_rule_market_allowed_rejects_when_not_listed(context_factory, plan_factory):
    context = context_factory(limits__allowed_markets=["ETH-PERP"])
    result = rule_market_allowed(context, plan_factory(market="BTC-PERP"))
    assert result.passed is False
    assert result.code is RiskRejectionCode.MARKET_NOT_ALLOWED


def test_rule_market_allowed_rejects_when_list_is_empty(context_factory, plan_factory):
    """Empty allowed_markets is deny-all, matching runtime_market_data's fail-closed
    direction for the same configuration field -- not unconfigured/allow-all."""
    context = context_factory(limits__allowed_markets=[])
    result = rule_market_allowed(context, plan_factory(market="ANYTHING"))
    assert result.passed is False
    assert result.code is RiskRejectionCode.MARKET_NOT_ALLOWED


def test_rule_market_allowed_normalizes_configured_entry(context_factory, plan_factory):
    context = context_factory(limits__allowed_markets=[" btc-perp "])
    assert rule_market_allowed(context, plan_factory(market="BTC-PERP")) == PASS


def test_rule_market_allowed_normalizes_plan_market(context_factory, plan_factory):
    context = context_factory(limits__allowed_markets=["BTC-PERP"])
    assert rule_market_allowed(context, plan_factory(market=" btc-perp ")) == PASS


def test_rule_market_allowed_rejects_absent_market_with_context_intact(
    context_factory, plan_factory
):
    context = context_factory(limits__allowed_markets=["ETH-PERP"])
    result = rule_market_allowed(context, plan_factory(market="BTC-PERP"))
    assert result.passed is False
    assert result.code is RiskRejectionCode.MARKET_NOT_ALLOWED
    assert result.limit_value is None
    assert result.requested_value is None
    assert "BTC-PERP" in result.message


# --- 11: order type allowed -----------------------------------------------


def test_rule_order_type_allowed_passes_when_listed(context_factory, plan_factory):
    context = context_factory(limits__allowed_order_types=["market", "limit"])
    assert rule_order_type_allowed(context, plan_factory(order_type="market")) == PASS


def test_rule_order_type_allowed_rejects_when_not_listed(context_factory, plan_factory):
    context = context_factory(limits__allowed_order_types=["limit"])
    result = rule_order_type_allowed(context, plan_factory(order_type="market"))
    assert result.passed is False
    assert result.code is RiskRejectionCode.ORDER_TYPE_NOT_ALLOWED


def test_rule_order_type_allowed_empty_list_is_unconfigured(context_factory, plan_factory):
    context = context_factory(limits__allowed_order_types=[])
    assert rule_order_type_allowed(context, plan_factory(order_type="market")) == PASS


# --- 12: action / side coherence ------------------------------------------


def test_rule_action_side_valid_passes_coherent_open(context_factory, plan_factory):
    plan = plan_factory(action="open", is_risk_increasing=True)
    assert rule_action_side_valid(context_factory(), plan) == PASS


def test_rule_action_side_valid_passes_coherent_close(context_factory, plan_factory):
    plan = plan_factory(action="close", is_risk_increasing=False)
    assert rule_action_side_valid(context_factory(), plan) == PASS


def test_rule_action_side_valid_rejects_incoherent_combination(context_factory, plan_factory):
    plan = plan_factory(action="open", is_risk_increasing=False)
    result = rule_action_side_valid(context_factory(), plan)
    assert result.passed is False
    assert result.code is RiskRejectionCode.INVALID_ORDER


def test_rule_action_side_valid_rejects_unknown_side(context_factory, plan_factory):
    plan = plan_factory(side="sideways")
    result = rule_action_side_valid(context_factory(), plan)
    assert result.passed is False
    assert result.code is RiskRejectionCode.INVALID_ORDER


# --- 13: nav available ----------------------------------------------------


def test_rule_nav_available_passes_with_positive_nav(context_factory, plan_factory):
    assert rule_nav_available(context_factory(nav=Decimal("1")), plan_factory()) == PASS


def test_rule_nav_available_rejects_nonpositive_nav(context_factory, plan_factory):
    result = rule_nav_available(context_factory(nav=Decimal("0")), plan_factory())
    assert result.passed is False
    assert result.code is RiskRejectionCode.INVALID_ORDER


# --- 14: positions available ----------------------------------------------


def test_rule_positions_available_passes_for_open(context_factory, plan_factory):
    assert rule_positions_available(context_factory(), plan_factory(action="open")) == PASS


def test_rule_positions_available_passes_close_with_position(context_factory, plan_factory):
    context = context_factory(positions={"BTC-PERP": _position("BTC-PERP", "1", "100")})
    plan = plan_factory(action="close", is_risk_increasing=False, market="BTC-PERP")
    assert rule_positions_available(context, plan) == PASS


def test_rule_positions_available_rejects_close_without_position(context_factory, plan_factory):
    plan = plan_factory(action="close", is_risk_increasing=False, market="BTC-PERP")
    result = rule_positions_available(context_factory(positions={}), plan)
    assert result.passed is False
    assert result.code is RiskRejectionCode.INVALID_ORDER


# --- 15: max order notional -----------------------------------------------


def test_rule_max_order_notional_passes_below_limit(context_factory, plan_factory):
    context = context_factory(limits__max_order_notional=Decimal("500"))
    assert rule_max_order_notional(context, plan_factory(notional=Decimal("400"))) == PASS


def test_rule_max_order_notional_boundary_equal_passes(context_factory, plan_factory):
    context = context_factory(limits__max_order_notional=Decimal("500"))
    assert rule_max_order_notional(context, plan_factory(notional=Decimal("500"))) == PASS


def test_rule_max_order_notional_rejects_above_limit(context_factory, plan_factory):
    context = context_factory(limits__max_order_notional=Decimal("500"))
    result = rule_max_order_notional(context, plan_factory(notional=Decimal("600")))
    assert result.passed is False
    assert result.code is RiskRejectionCode.MAX_ORDER_EXCEEDED
    assert result.limit_value == q(Decimal("500"))
    assert result.requested_value == q(Decimal("600"))


def test_rule_max_order_notional_zero_is_unconfigured(context_factory, plan_factory):
    context = context_factory(limits__max_order_notional=Decimal("0"))
    assert rule_max_order_notional(context, plan_factory(notional=Decimal("999999"))) == PASS


# --- 16: max position -----------------------------------------------------


def test_rule_max_position_passes_below_absolute(context_factory, plan_factory):
    context = context_factory(
        limits__max_position_notional=Decimal("1500"),
        positions={"BTC-PERP": _position("BTC-PERP", "1", "1000")},
    )
    plan = plan_factory(market="BTC-PERP", notional=Decimal("400"))
    assert rule_max_position(context, plan) == PASS


def test_rule_max_position_rejects_above_absolute(context_factory, plan_factory):
    context = context_factory(
        limits__max_position_notional=Decimal("1500"),
        positions={"BTC-PERP": _position("BTC-PERP", "1", "1000")},
    )
    plan = plan_factory(market="BTC-PERP", notional=Decimal("600"))
    result = rule_max_position(context, plan)
    assert result.passed is False
    assert result.code is RiskRejectionCode.MAX_POSITION_EXCEEDED
    assert result.limit_value == q(Decimal("1500"))
    assert result.requested_value == q(Decimal("1600"))


def test_rule_max_position_rejects_above_pct_nav(context_factory, plan_factory):
    context = context_factory(
        nav=Decimal("10000"), limits__max_position_pct_nav=Decimal("0.1")
    )
    plan = plan_factory(market="BTC-PERP", notional=Decimal("1500"))
    result = rule_max_position(context, plan)
    assert result.passed is False
    assert result.code is RiskRejectionCode.MAX_POSITION_EXCEEDED
    assert result.limit_value == q(Decimal("1000"))


def test_rule_max_position_skipped_for_reduce(context_factory, plan_factory):
    context = context_factory(limits__max_position_notional=Decimal("1"))
    plan = plan_factory(
        action="reduce", is_risk_increasing=False, notional=Decimal("999999")
    )
    assert rule_max_position(context, plan) == PASS


# --- 17: max market exposure ----------------------------------------------


def test_rule_max_market_exposure_passes_below(context_factory, plan_factory):
    context = context_factory(
        nav=Decimal("10000"), limits__max_market_exposure_pct_nav=Decimal("0.1")
    )
    assert rule_max_market_exposure(context, plan_factory(notional=Decimal("500"))) == PASS


def test_rule_max_market_exposure_rejects_above(context_factory, plan_factory):
    context = context_factory(
        nav=Decimal("10000"), limits__max_market_exposure_pct_nav=Decimal("0.1")
    )
    result = rule_max_market_exposure(context, plan_factory(notional=Decimal("1500")))
    assert result.passed is False
    assert result.code is RiskRejectionCode.MAX_MARKET_EXPOSURE_EXCEEDED
    assert result.limit_value == q(Decimal("1000"))
    assert result.requested_value == q(Decimal("1500"))


def test_rule_max_market_exposure_zero_is_unconfigured(context_factory, plan_factory):
    context = context_factory(limits__max_market_exposure_pct_nav=Decimal("0"))
    assert rule_max_market_exposure(context, plan_factory(notional=Decimal("999999"))) == PASS


# --- 18: max total exposure -----------------------------------------------


def test_rule_max_total_exposure_passes_below(context_factory, plan_factory):
    context = context_factory(
        nav=Decimal("10000"),
        limits__max_total_exposure_pct_nav=Decimal("0.2"),
        positions={"ETH-PERP": _position("ETH-PERP", "1", "1000")},
    )
    assert rule_max_total_exposure(context, plan_factory(notional=Decimal("500"))) == PASS


def test_rule_max_total_exposure_rejects_above(context_factory, plan_factory):
    context = context_factory(
        nav=Decimal("10000"),
        limits__max_total_exposure_pct_nav=Decimal("0.2"),
        positions={"ETH-PERP": _position("ETH-PERP", "1", "1800")},
    )
    result = rule_max_total_exposure(context, plan_factory(notional=Decimal("500")))
    assert result.passed is False
    assert result.code is RiskRejectionCode.MAX_TOTAL_EXPOSURE_EXCEEDED
    assert result.limit_value == q(Decimal("2000"))
    assert result.requested_value == q(Decimal("2300"))


def test_rule_max_total_exposure_skipped_for_close(context_factory, plan_factory):
    context = context_factory(limits__max_total_exposure_pct_nav=Decimal("0.0001"))
    plan = plan_factory(action="close", is_risk_increasing=False, notional=Decimal("999999"))
    assert rule_max_total_exposure(context, plan) == PASS


# --- 19: max leverage -----------------------------------------------------


def test_rule_max_leverage_passes_below_limit(context_factory, plan_factory):
    context = context_factory(nav=Decimal("1000"), limits__max_leverage=Decimal("2"))
    assert rule_max_leverage(context, plan_factory(notional=Decimal("1500"))) == PASS


def test_rule_max_leverage_boundary_equal_passes(context_factory, plan_factory):
    context = context_factory(nav=Decimal("1000"), limits__max_leverage=Decimal("2"))
    assert rule_max_leverage(context, plan_factory(notional=Decimal("2000"))) == PASS


def test_rule_max_leverage_rejects_above_limit(context_factory, plan_factory):
    context = context_factory(nav=Decimal("1000"), limits__max_leverage=Decimal("2"))
    result = rule_max_leverage(context, plan_factory(notional=Decimal("2500"), action="open"))
    assert result.passed is False
    assert result.code is RiskRejectionCode.MAX_LEVERAGE_EXCEEDED
    assert result.limit_value == q(Decimal("2"))
    assert result.requested_value == q(Decimal("2.5"))


# --- 20: sufficient collateral --------------------------------------------


def test_rule_sufficient_collateral_passes(context_factory, plan_factory):
    context = context_factory(cash_balance=Decimal("1500"), limits__max_leverage=Decimal("2"))
    assert rule_sufficient_collateral(context, plan_factory(notional=Decimal("2000"))) == PASS


def test_rule_sufficient_collateral_rejects_full_notional_when_no_leverage(
    context_factory, plan_factory
):
    context = context_factory(cash_balance=Decimal("1000"), limits__max_leverage=Decimal("1"))
    result = rule_sufficient_collateral(context, plan_factory(notional=Decimal("2000")))
    assert result.passed is False
    assert result.code is RiskRejectionCode.INSUFFICIENT_BALANCE
    assert result.limit_value == q(Decimal("1000"))
    assert result.requested_value == q(Decimal("2000"))


def test_rule_sufficient_collateral_skipped_for_reduce(context_factory, plan_factory):
    context = context_factory(cash_balance=Decimal("0"), limits__max_leverage=Decimal("1"))
    plan = plan_factory(action="reduce", is_risk_increasing=False, notional=Decimal("999999"))
    assert rule_sufficient_collateral(context, plan) == PASS


# --- 21: daily loss -------------------------------------------------------


def test_rule_daily_loss_passes_within_limit(context_factory, plan_factory):
    context = context_factory(
        nav=Decimal("9500"), day_start_nav=Decimal("10000"),
        limits__max_daily_loss_pct=Decimal("0.1"),
    )
    assert rule_daily_loss(context, plan_factory()) == PASS


def test_rule_daily_loss_rejects_beyond_limit(context_factory, plan_factory):
    context = context_factory(
        nav=Decimal("8500"), day_start_nav=Decimal("10000"),
        limits__max_daily_loss_pct=Decimal("0.1"),
    )
    result = rule_daily_loss(context, plan_factory())
    assert result.passed is False
    assert result.code is RiskRejectionCode.DAILY_LOSS_LIMIT
    assert result.limit_value == q(Decimal("1000"))
    assert result.requested_value == q(Decimal("1500"))


def test_rule_daily_loss_zero_is_unconfigured(context_factory, plan_factory):
    context = context_factory(
        nav=Decimal("1"), day_start_nav=Decimal("10000"),
        limits__max_daily_loss_pct=Decimal("0"),
    )
    assert rule_daily_loss(context, plan_factory()) == PASS


# --- 22: drawdown ---------------------------------------------------------


def test_rule_drawdown_passes_within_limit(context_factory, plan_factory):
    context = context_factory(
        nav=Decimal("9000"), peak_nav=Decimal("10000"),
        limits__max_drawdown_pct=Decimal("0.2"),
    )
    assert rule_drawdown(context, plan_factory()) == PASS


def test_rule_drawdown_rejects_beyond_limit(context_factory, plan_factory):
    context = context_factory(
        nav=Decimal("7000"), peak_nav=Decimal("10000"),
        limits__max_drawdown_pct=Decimal("0.2"),
    )
    result = rule_drawdown(context, plan_factory())
    assert result.passed is False
    assert result.code is RiskRejectionCode.DRAWDOWN_LIMIT
    assert result.limit_value == q(Decimal("2000"))
    assert result.requested_value == q(Decimal("3000"))


def test_rule_drawdown_skipped_for_close(context_factory, plan_factory):
    context = context_factory(
        nav=Decimal("1"), peak_nav=Decimal("10000"),
        limits__max_drawdown_pct=Decimal("0.01"),
    )
    plan = plan_factory(action="close", is_risk_increasing=False)
    assert rule_drawdown(context, plan) == PASS


# --- 23: slippage ---------------------------------------------------------


def test_rule_slippage_within_limit_passes(context_factory, plan_factory):
    context = context_factory(limits__max_slippage_bps=100)
    assert rule_slippage_within_limit(context, plan_factory(notional=Decimal("100"))) == PASS


def test_rule_slippage_within_limit_rejects_on_illiquid_market(context_factory, plan_factory):
    context = context_factory(
        market=_liquid_book(volume=Decimal("0")), limits__max_slippage_bps=50
    )
    result = rule_slippage_within_limit(context, plan_factory(notional=Decimal("100")))
    assert result.passed is False
    assert result.code is RiskRejectionCode.SLIPPAGE_TOO_HIGH
    assert result.limit_value == q(Decimal("50"))
    assert result.requested_value == q(Decimal("500"))


def test_rule_slippage_zero_is_unconfigured(context_factory, plan_factory):
    context = context_factory(market=_liquid_book(volume=Decimal("0")), limits__max_slippage_bps=0)
    assert rule_slippage_within_limit(context, plan_factory()) == PASS


def test_rule_slippage_applies_to_close(context_factory, plan_factory):
    # Slippage is charged on closes too, so rule 23 must NOT skip risk-decreasing.
    context = context_factory(
        market=_liquid_book(volume=Decimal("0")), limits__max_slippage_bps=50
    )
    plan = plan_factory(action="close", is_risk_increasing=False, notional=Decimal("100"))
    result = rule_slippage_within_limit(context, plan)
    assert result.passed is False
    assert result.code is RiskRejectionCode.SLIPPAGE_TOO_HIGH


# --- 24: cooldown ---------------------------------------------------------


def test_rule_cooldown_passes_after_window(context_factory, plan_factory):
    context = context_factory(
        limits__cooldown_seconds=5, last_intent_at=NOW - timedelta(seconds=10)
    )
    assert rule_cooldown(context, plan_factory()) == PASS


def test_rule_cooldown_boundary_equal_passes(context_factory, plan_factory):
    context = context_factory(
        limits__cooldown_seconds=5, last_intent_at=NOW - timedelta(seconds=5)
    )
    assert rule_cooldown(context, plan_factory()) == PASS


def test_rule_cooldown_rejects_within_window(context_factory, plan_factory):
    context = context_factory(
        limits__cooldown_seconds=60, last_intent_at=NOW - timedelta(seconds=2)
    )
    result = rule_cooldown(context, plan_factory())
    assert result.passed is False
    assert result.code is RiskRejectionCode.COOLDOWN_ACTIVE
    assert result.limit_value == q(Decimal("60"))
    assert result.requested_value == q(Decimal("2"))


def test_rule_cooldown_never_blocks_reduce(context_factory, plan_factory):
    context = context_factory(
        limits__cooldown_seconds=60, last_intent_at=NOW - timedelta(seconds=1)
    )
    plan = plan_factory(action="reduce", is_risk_increasing=False)
    assert rule_cooldown(context, plan) == PASS


def test_rule_cooldown_zero_is_unconfigured(context_factory, plan_factory):
    context = context_factory(limits__cooldown_seconds=0, last_intent_at=NOW)
    assert rule_cooldown(context, plan_factory()) == PASS


# --- 25: close only -------------------------------------------------------


def test_rule_close_only_passes_when_not_close_only(context_factory, plan_factory):
    assert rule_close_only(context_factory(), plan_factory(is_risk_increasing=True)) == PASS


def test_rule_close_only_rejects_risk_increasing_in_close_only(context_factory, plan_factory):
    context = context_factory(state__close_only=True, state__close_only_reason="drawdown")
    result = rule_close_only(context, plan_factory(action="open", is_risk_increasing=True))
    assert result.passed is False
    assert result.code is RiskRejectionCode.CLOSE_ONLY_MODE


def test_rule_close_only_triggered_by_limits_flag(context_factory, plan_factory):
    context = context_factory(limits__close_only=True)
    result = rule_close_only(context, plan_factory(action="increase", is_risk_increasing=True))
    assert result.passed is False
    assert result.code is RiskRejectionCode.CLOSE_ONLY_MODE


# --- cross-cutting: skip semantics ----------------------------------------


def test_reduce_only_close_skips_exposure_rules(context_factory, plan_factory):
    context = context_factory(state__close_only=True, state__close_only_reason="manual")
    plan = plan_factory(action="close", reduce_only=True, is_risk_increasing=False)
    assert rule_close_only(context, plan) == PASS
    assert rule_max_total_exposure(context, plan) == PASS


def test_reduce_close_skips_rules_15_through_22_and_24(context_factory, plan_factory):
    context = context_factory(
        nav=Decimal("100"),
        cash_balance=Decimal("0"),
        day_start_nav=Decimal("10000"),
        peak_nav=Decimal("10000"),
        last_intent_at=NOW - timedelta(seconds=1),
        limits__max_order_notional=Decimal("1"),
        limits__max_position_notional=Decimal("1"),
        limits__max_market_exposure_pct_nav=Decimal("0.0001"),
        limits__max_total_exposure_pct_nav=Decimal("0.0001"),
        limits__max_leverage=Decimal("1"),
        limits__max_daily_loss_pct=Decimal("0.0001"),
        limits__max_drawdown_pct=Decimal("0.0001"),
        limits__cooldown_seconds=600,
        positions={"BTC-PERP": _position("BTC-PERP", "5", "1000")},
    )
    plan = plan_factory(
        market="BTC-PERP", action="reduce", is_risk_increasing=False, notional=Decimal("999999")
    )
    skipped = [
        rule_max_order_notional,
        rule_max_position,
        rule_max_market_exposure,
        rule_max_total_exposure,
        rule_max_leverage,
        rule_sufficient_collateral,
        rule_daily_loss,
        rule_drawdown,
        rule_cooldown,
    ]
    for rule in skipped:
        assert rule(context, plan) == PASS, rule.__name__
