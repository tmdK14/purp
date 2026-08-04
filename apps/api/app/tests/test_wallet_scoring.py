from app.services.wallet_scoring import (
    effective_voices, max_drawdown, score_wallet,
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


# The cohort-vote ``consensus_target`` aggregator was removed with the dead
# paper-vault selection path; its unit tests were removed with it.
