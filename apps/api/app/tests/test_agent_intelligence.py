from app.services.agent_intelligence import build_agent_plan, size_position


def _row(**overrides):
    row = {
        "market_id": "hyperliquid:SOL",
        "symbol": "SOL",
        "venue": "Hyperliquid",
        "venue_slug": "hyperliquid",
        "base_asset": "SOL",
        "price": 100.0,
        "annualized_funding": 0.25,
        "spread_bps": 2.0,
        "depth_10bps_bid": 1_000_000.0,
        "depth_10bps_ask": 1_000_000.0,
        "depth_50bps_bid": 5_000_000.0,
        "depth_50bps_ask": 5_000_000.0,
        "open_interest_usd": 100_000_000.0,
        "quality_score": 85.0,
        "interest_score": 70.0,
        "risk_score": 75.0,
        "liquidity_score": 90.0,
        "age_seconds": 20.0,
        "stale": False,
    }
    row.update(overrides)
    return row


def _policy(**overrides):
    policy = {
        "side": "long",
        "account_equity_usd": 100_000.0,
        "signal_confidence": 0.5,
        "requested_leverage": 2.0,
        "max_leverage": 3.0,
        "max_position_pct": 0.10,
        "risk_budget_pct": 0.01,
        "stop_distance_pct": 0.05,
        "holding_hours": 8.0,
        "max_slippage_bps": 30.0,
        "max_abs_annualized_funding": 1.0,
        "min_execution_score": 40.0,
        "require_fresh": True,
        "reject_low_confidence": True,
    }
    policy.update(overrides)
    return policy


def test_position_sizing_uses_tightest_cap_and_confidence():
    result = size_position(
        account_equity_usd=100_000,
        signal_confidence=0.5,
        requested_leverage=2,
        max_position_pct=0.10,
        risk_budget_pct=0.01,
        stop_distance_pct=0.20,
    )
    assert result["position_cap_usd"] == 10_000
    assert result["risk_cap_usd"] == 5_000
    assert result["proposed_notional_usd"] == 2_500
    assert result["proposed_margin_usd"] == 1_250
    assert result["binding_constraint"] == "risk_budget"


def test_agent_plan_approves_bounded_liquid_plan():
    result = build_agent_plan(_row(), _policy())
    assert result["approved"] is True
    assert result["status"] == "approved_for_handoff"
    assert result["execution"]["enabled"] is False
    assert result["sizing"]["proposed_notional_usd"] == 5_000
    assert all(check["passed"] for check in result["checks"])
    assert result["monitor"]["max_loss_usd"] == 1_000


def test_agent_plan_rejects_stale_high_leverage_and_unknown_book():
    result = build_agent_plan(
        _row(
            stale=True,
            depth_10bps_bid=None,
            depth_10bps_ask=None,
            depth_50bps_bid=None,
            depth_50bps_ask=None,
        ),
        _policy(requested_leverage=5.0),
    )
    assert result["approved"] is False
    failed = {check["name"] for check in result["checks"] if not check["passed"]}
    assert {"leverage", "fresh_data", "slippage"}.issubset(failed)


def test_agent_plan_rejects_invalid_side():
    try:
        build_agent_plan(_row(), _policy(side="buy"))
    except ValueError as exc:
        assert "side" in str(exc)
    else:
        raise AssertionError("invalid side must fail")
