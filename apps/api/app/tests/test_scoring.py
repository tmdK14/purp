from app.services.explanations import build_explanation, build_status_tags
from app.services.scoring import MarketFeatures, score_universe


def _universe():
    # A clean deep market, a thin wide market, and a distorted-funding market.
    clean = MarketFeatures(
        market_id=1, symbol="BTCUSDT", spread_bps=1.0, depth_10bps=5e6, depth_50bps=2e7,
        orderbook_imbalance=0.5, volume_24h=9e9, open_interest_usd=9e9, oi_change_pct=12.0,
        funding_rate=0.00005, annualized_funding=0.05, basis_bps=2.0, realized_vol=1.0,
        volume_change_pct=5.0, data_completeness=1.0,
    )
    thin = MarketFeatures(
        market_id=2, symbol="SMALLUSDT", spread_bps=25.0, depth_10bps=1e4, depth_50bps=5e4,
        orderbook_imbalance=0.85, volume_24h=2e6, open_interest_usd=3e6, oi_change_pct=-2.0,
        funding_rate=-0.0001, annualized_funding=-0.1, basis_bps=-3.0, realized_vol=8.0,
        volume_change_pct=-1.0, data_completeness=0.6,
    )
    distorted = MarketFeatures(
        market_id=3, symbol="HOTUSDT", spread_bps=4.0, depth_10bps=8e5, depth_50bps=3e6,
        orderbook_imbalance=0.55, volume_24h=2e9, open_interest_usd=1.5e9, oi_change_pct=40.0,
        funding_rate=0.0009, annualized_funding=0.98, basis_bps=35.0, realized_vol=6.0,
        volume_change_pct=80.0, data_completeness=1.0,
    )
    return [clean, thin, distorted]


def test_scores_in_range_and_present():
    scores = score_universe(_universe())
    assert len(scores) == 3
    for s in scores:
        assert s.quality_score is None or 0 <= s.quality_score <= 100
        assert s.interest_score is None or 0 <= s.interest_score <= 100


def test_clean_market_has_high_quality():
    scores = {s.market_id: s for s in score_universe(_universe())}
    assert scores[1].quality_score > scores[2].quality_score  # clean BTC cleaner than hot
    assert scores[1].liquidity_score > scores[2].liquidity_score


def test_distorted_market_has_high_interest():
    scores = {s.market_id: s for s in score_universe(_universe())}
    # HOTUSDT has OI +40%, vol +80%, extreme funding & basis -> most interesting.
    assert scores[3].interest_score == max(s.interest_score for s in scores.values())


def test_single_market_cohort_is_unscored_not_fake_fifty():
    # A 1-market cohort can't be percentile-ranked; emit None, not a neutral 50.
    f = MarketFeatures(market_id=42, symbol="ONLY", spread_bps=2.0, volume_24h=1e6,
                       annualized_funding=0.05, basis_bps=1.0, realized_vol=2.0)
    scores = score_universe([f])
    assert len(scores) == 1
    assert scores[0].quality_score is None
    assert scores[0].interest_score is None


def test_missing_data_reweights_not_crashes():
    # Two markets (so the cohort is rankable) where one has only partial data.
    f = MarketFeatures(market_id=9, symbol="X", spread_bps=2.0, volume_24h=1e6)
    g = MarketFeatures(market_id=10, symbol="Y", spread_bps=8.0, volume_24h=3e6)
    scores = {s.market_id: s for s in score_universe([f, g])}
    assert len(scores) == 2
    # Should still produce a quality score from available components.
    assert scores[9].quality_score is not None


def test_tags_and_explanation_no_advice_language():
    feats = _universe()
    scores = {s.market_id: s for s in score_universe(feats)}
    fmap = {f.market_id: f for f in feats}
    text = build_explanation(fmap[3], scores[3], "Binance Futures", "HOT")
    tags = build_status_tags(fmap[3], scores[3])
    assert isinstance(tags, list) and tags
    banned = ["buy now", "short this", "guaranteed", "profit opportunity", "prediction"]
    lower = text.lower()
    assert not any(b in lower for b in banned)
