from app.services.wallet_scoring import (
    consensus_target, effective_voices, mark_paper_vault, max_drawdown, score_wallet,
)


def test_wallet_score_is_forward_only_and_requires_observations():
    short = score_wallet([100, 101, 102], longevity_days=2, min_observations=4)
    assert short["eligible"] is False
    assert short["skill_score"] == 0

    full = score_wallet([100, 103, 101, 106, 110], longevity_days=30, min_observations=5)
    assert full["eligible"] is True
    assert full["return_pct"] == 10.0
    assert full["max_drawdown_pct"] > 0
    assert 0 <= full["skill_score"] <= 100


def test_max_drawdown_uses_running_peak():
    assert round(max_drawdown([100, 120, 90, 110]) * 100, 2) == 25.0


def test_effective_voices_penalizes_concentration():
    assert effective_voices([1, 1, 1]) == 3
    assert effective_voices([10, 1, 1]) < 2


def test_consensus_weights_skill_and_conviction_but_stays_bounded():
    positions = [
        {"skill_score": 90, "account_value_usd": 100_000, "notional_usd": 50_000, "signed_size": 1},
        {"skill_score": 80, "account_value_usd": 100_000, "notional_usd": 20_000, "signed_size": 1},
        {"skill_score": 70, "account_value_usd": 100_000, "notional_usd": 10_000, "signed_size": 1},
        {"skill_score": 50, "account_value_usd": 100_000, "notional_usd": 100_000, "signed_size": -1},
    ]
    result = consensus_target(positions, min_effective_voices=3)
    assert result["effective_voices"] >= 3
    assert 0 < result["target_allocation"] <= 1


def test_consensus_sits_in_cash_when_weight_is_concentrated():
    positions = [
        {"skill_score": 100, "account_value_usd": 100, "notional_usd": 100, "signed_size": 1},
        {"skill_score": 10, "account_value_usd": 100, "notional_usd": 10, "signed_size": 1},
        {"skill_score": 10, "account_value_usd": 100, "notional_usd": 10, "signed_size": -1},
    ]
    result = consensus_target(positions, min_effective_voices=3)
    assert result["target_allocation"] == 0
    assert result["reason"] == "insufficient_effective_voices"


def test_paper_mark_uses_previous_allocation_without_lookahead():
    result = mark_paper_vault(
        previous_nav=100, previous_hold_nav=100, previous_price=100,
        current_price=110, previous_allocation=-0.5, target_allocation=0.25,
    )
    assert result["nav"] == 95
    assert result["hold_nav"] == 110
    assert result["turnover"] == 0.75
