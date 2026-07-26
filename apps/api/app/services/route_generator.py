"""Propose candidate strategies, compile them, and version them immutably.

Three meaningfully different routes by default — not three phrasings of one
idea. The point of the Route Lab is that the user chooses between genuinely
different *methods* of pursuing their goal, then sees each one tested.

The model writes StrategySpec JSON. It gets exactly one repair attempt with the
validation errors handed back, because a spec that still fails after being shown
precisely what was wrong is a spec we should surface as a failure rather than
keep paying to retry. Whatever survives is compiled and validated against real
data coverage before the user is asked to choose.
"""
from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Optional

from pydantic import ValidationError
from sqlmodel import Session, select

from ..models import AgentProfileVersion, AgentRoute, AgentRouteVersion, StrategyAgent, utcnow
from ..schemas.strategy_spec import StrategySpec
from . import llm
from .agent_creator import profile_as_dict
from .route_validator import validate_route
from .strategy_compiler import compile_spec

ROUTE_SYSTEM = """\
You design candidate trading strategies ("routes") for an agent on Purp, and \
express each one as a StrategySpec JSON object.

Return ONLY a JSON object of the form {"routes": [ ... ]}, with exactly 3 \
entries. Each entry is:
  {"label": "Route A", "thesis": "<2-3 plain sentences>", "spec": { ...StrategySpec... }}

The three routes MUST be meaningfully different methods, not variations in \
threshold. Prefer genuinely distinct approaches, e.g. following tracked-wallet \
consensus, fading crowded positioning, or trading momentum with a funding filter.

StrategySpec is a closed schema. Every field below is required unless marked \
optional, and NO other keys are permitted anywhere.

  spec_version: "strategy-spec-v1"
  thesis: string
  universe: {symbols: [str], max_markets: int 1-50, asset_class: "crypto"|"pre_ipo", exclude_symbols: [str]}
  data_requirements: [{source, timeframe?, lookback_periods, max_age_seconds, required}]
  indicators: [{name, kind, source, timeframe?, period, secondary_period?}]
  entry / confirmation? / exit?: a ConditionGroup
  no_trade_rules: [{reason, condition: ConditionGroup}]
  sizing: {method, fraction, notional_usd?, target_volatility_annual?, max_leverage}
  stops: {stop_loss_pct?, take_profit_pct?, trailing_stop_pct?, max_holding_periods?}
  portfolio: {direction, max_concurrent_positions, max_gross_exposure,
              max_position_per_market, max_daily_loss_pct, max_drawdown_pct, cooldown_seconds}
  execution: {venues, order_type, max_slippage_bps, min_liquidity_usd,
              taker_fee_bps, slippage_bps, apply_funding}
  freshness: {on_stale_data, max_consecutive_stale_runs}
  emergency: {on_risk_breach, on_venue_error, max_consecutive_errors}
  evaluation_interval_seconds: int 60-86400
  expected_trades_per_week: number, optional

A ConditionGroup is {op, conditions: [Condition], groups: [ConditionGroup]} where \
op is "all_of"|"any_of"|"none_of". Nesting is limited to TWO levels.
A Condition is {left: Operand, comparator, right: Operand, right_upper?: Operand, persistence: int}.
An Operand sets EXACTLY ONE of: indicator (a declared indicator's name), \
constant (a number), or field_ref (a data source name).

Closed vocabularies — using any value outside these lists is an error:
  source / field_ref: market_price, funding, open_interest, orderbook, trade_flow,
                      wallet_positions, wallet_fills, wallet_scores, news, document
  timeframe: 1m, 5m, 15m, 1h, 4h, 1d
  indicator kind: sma, ema, rsi, atr, realized_volatility, return_pct, zscore,
                  percentile_rank, wallet_net_exposure, wallet_consensus,
                  funding_rate, open_interest_change
  comparator: gt, gte, lt, lte, crosses_above, crosses_below, between
              (between requires right_upper)
  sizing method: fixed_fraction, fixed_notional, volatility_target, signal_proportional
  direction: long_only, short_only, long_short
  venues: hyperliquid, lighter
  order_type: market, limit
  on_stale_data: skip, close_positions, halt
  on_risk_breach: halt, close_positions, close_and_halt
  on_venue_error: retry, skip, halt

Hard rules that will otherwise fail validation:
  * indicator names are lowercase_snake_case, unique, and every indicator
    referenced in a condition must be declared in `indicators`
  * every indicator's `source` must also appear in `data_requirements`
  * sizing.fraction must be <= portfolio.max_position_per_market
  * if sizing.max_leverage > 1, portfolio.max_gross_exposure must be >= it
  * news and document are NOT collected yet — do not build a route that requires
    them; a route depending on them can never fire

Respect the user's stated risk controls exactly. Never propose leverage, position \
size, loss limit, or direction beyond what they set.
"""


@dataclass
class GeneratedRoute:
    label: str
    thesis: str
    spec: StrategySpec
    validation: dict
    spec_hash: str
    compiler_version: str
    unsupported: list[str]


def _controls(profile: Optional[AgentProfileVersion]) -> dict:
    if profile is None:
        return {}
    try:
        return json.loads(profile.controls_json)
    except json.JSONDecodeError:
        return {}


# ---- Deterministic fallback templates ---------------------------------------
#
# Used when no model provider is configured. These are real, testable strategies
# — not stubs — so the Route Lab, the simulator and the approval flow can all be
# exercised end-to-end without a key. They are generic by construction, and the
# UI labels them as templates so nobody mistakes one for a tailored proposal.


def _default_symbols(session: Session, venues: list[str], limit: int = 2) -> list[str]:
    """Markets this deployment actually collects, for when the goal names none.

    Hardcoding a symbol here would produce templates that fail validation on any
    deployment not collecting that market — which reads to the user as "the
    system is broken" rather than "you didn't say which market".
    """
    from ..models import Market, Venue as VenueModel

    venue_ids = [
        v.id for v in session.exec(
            select(VenueModel).where(VenueModel.slug.in_(venues or ["hyperliquid"]))
        ).all()
    ]
    if not venue_ids:
        return []
    markets = session.exec(
        select(Market)
        .where(Market.venue_id.in_(venue_ids), Market.is_active == True)  # noqa: E712
        .limit(200)
    ).all()
    preferred = ["BTC", "ETH", "SOL"]
    available = {(m.base_asset or m.symbol).upper() for m in markets if m.base_asset or m.symbol}
    ordered = [s for s in preferred if s in available] + sorted(available - set(preferred))
    return ordered[:limit]


def _template_specs(symbols: list[str], venues: list[str], controls: dict) -> list[tuple[str, str, dict]]:
    venues = venues or ["hyperliquid"]
    symbols = symbols or ["BTC"]
    fraction = float(controls.get("per_trade_fraction", 0.02))
    leverage = float(controls.get("max_leverage", 1.0))
    direction = controls.get("direction", "long_short")

    def base(indicators, entry, confirmation, exit_group, thesis, sources, no_trade=None):
        return {
            "spec_version": "strategy-spec-v1",
            "thesis": thesis,
            "universe": {"symbols": symbols, "max_markets": max(1, len(symbols))},
            "data_requirements": sources,
            "indicators": indicators,
            "entry": entry,
            "confirmation": confirmation,
            "exit": exit_group,
            "no_trade_rules": no_trade or [],
            "sizing": {"method": "fixed_fraction", "fraction": fraction, "max_leverage": leverage},
            "stops": {"stop_loss_pct": 0.05, "take_profit_pct": 0.12},
            "portfolio": {
                "direction": direction,
                "max_concurrent_positions": max(1, len(symbols)),
                "max_gross_exposure": max(1.0, leverage),
                "max_position_per_market": max(fraction, 0.25),
                "max_daily_loss_pct": float(controls.get("max_daily_loss_pct", 0.05)),
                "max_drawdown_pct": float(controls.get("max_drawdown_pct", 0.20)),
            },
            "execution": {"venues": venues},
            "evaluation_interval_seconds": 3600,
        }

    price = {"source": "market_price", "timeframe": "1h", "lookback_periods": 200, "max_age_seconds": 7200}
    funding = {"source": "funding", "lookback_periods": 100, "max_age_seconds": 7200}
    wallets = {"source": "wallet_positions", "lookback_periods": 200, "max_age_seconds": 7200}

    wallet_route = base(
        indicators=[
            {"name": "wallet_bias", "kind": "wallet_net_exposure", "source": "wallet_positions"},
            {"name": "trend", "kind": "sma", "source": "market_price", "timeframe": "1h", "period": 24},
            {"name": "funding_now", "kind": "funding_rate", "source": "funding"},
        ],
        entry={"op": "all_of", "conditions": [
            {"left": {"indicator": "wallet_bias"}, "comparator": "gt", "right": {"constant": 0.25}, "persistence": 2},
        ], "groups": []},
        confirmation={"op": "all_of", "conditions": [
            {"left": {"field_ref": "market_price"}, "comparator": "gt", "right": {"indicator": "trend"}, "persistence": 1},
            {"left": {"indicator": "funding_now"}, "comparator": "lt", "right": {"constant": 0.0006}, "persistence": 1},
        ], "groups": []},
        exit_group={"op": "any_of", "conditions": [
            {"left": {"indicator": "wallet_bias"}, "comparator": "lt", "right": {"constant": 0.05}, "persistence": 1},
        ], "groups": []},
        thesis=(
            "Follow the tracked-wallet cohort's net positioning, but only enter when "
            "price agrees with its own trend and funding is not already expensive. "
            "The wallets supply the idea; the trend and funding checks decide whether "
            "it is worth paying for right now."
        ),
        sources=[price, funding, wallets],
    )

    contrarian_route = base(
        indicators=[
            {"name": "wallet_bias", "kind": "wallet_net_exposure", "source": "wallet_positions"},
            {"name": "funding_z", "kind": "zscore", "source": "funding", "period": 72},
            {"name": "move_24h", "kind": "return_pct", "source": "market_price", "timeframe": "1h", "period": 24},
        ],
        entry={"op": "all_of", "conditions": [
            {"left": {"indicator": "funding_z"}, "comparator": "gt", "right": {"constant": 1.5}, "persistence": 2},
            {"left": {"indicator": "wallet_bias"}, "comparator": "gt", "right": {"constant": 0.5}, "persistence": 1},
        ], "groups": []},
        confirmation=None,
        exit_group={"op": "any_of", "conditions": [
            {"left": {"indicator": "funding_z"}, "comparator": "lt", "right": {"constant": 0.5}, "persistence": 1},
        ], "groups": []},
        thesis=(
            "Fade crowding rather than follow it. When funding is unusually expensive "
            "and the tracked wallets are heavily positioned the same way, the trade is "
            "already paid for — this route treats that as a reason to stand aside from "
            "the crowd, not to join it."
        ),
        sources=[price, funding, wallets],
        no_trade=[{
            "reason": "do not enter immediately after a large move",
            "condition": {"op": "any_of", "conditions": [
                {"left": {"indicator": "move_24h"}, "comparator": "gt", "right": {"constant": 0.15}, "persistence": 1},
            ], "groups": []},
        }],
    )

    momentum_route = base(
        indicators=[
            {"name": "fast_ma", "kind": "ema", "source": "market_price", "timeframe": "1h", "period": 12},
            {"name": "slow_ma", "kind": "ema", "source": "market_price", "timeframe": "1h", "period": 48},
            {"name": "oi_change", "kind": "open_interest_change", "source": "open_interest", "period": 24},
            {"name": "move_24h", "kind": "return_pct", "source": "market_price", "timeframe": "1h", "period": 24},
        ],
        entry={"op": "all_of", "conditions": [
            {"left": {"indicator": "fast_ma"}, "comparator": "crosses_above", "right": {"indicator": "slow_ma"}, "persistence": 1},
        ], "groups": []},
        confirmation={"op": "all_of", "conditions": [
            {"left": {"indicator": "oi_change"}, "comparator": "gt", "right": {"constant": 0.0}, "persistence": 1},
        ], "groups": []},
        exit_group={"op": "any_of", "conditions": [
            {"left": {"indicator": "fast_ma"}, "comparator": "crosses_below", "right": {"indicator": "slow_ma"}, "persistence": 1},
        ], "groups": []},
        thesis=(
            "Trade trend changes confirmed by rising open interest, so a move backed by "
            "new positioning is treated differently from one that is merely drifting. "
            "Entries are skipped right after an outsized move to avoid buying the top."
        ),
        sources=[
            price,
            {"source": "open_interest", "lookback_periods": 200, "max_age_seconds": 7200},
        ],
        no_trade=[{
            "reason": "do not chase after a large move",
            "condition": {"op": "any_of", "conditions": [
                {"left": {"indicator": "move_24h"}, "comparator": "gt", "right": {"constant": 0.12}, "persistence": 1},
            ], "groups": []},
        }],
    )

    return [
        ("Route A", wallet_route["thesis"], wallet_route),
        ("Route B", contrarian_route["thesis"], contrarian_route),
        ("Route C", momentum_route["thesis"], momentum_route),
    ]


# ---- Generation -------------------------------------------------------------


def _parse_routes(payload: dict) -> list[tuple[str, str, dict]]:
    routes = payload.get("routes")
    if not isinstance(routes, list) or not routes:
        raise llm.LLMError("model returned no routes")
    out: list[tuple[str, str, dict]] = []
    for n, entry in enumerate(routes[:5]):
        if not isinstance(entry, dict) or not isinstance(entry.get("spec"), dict):
            continue
        label = str(entry.get("label") or f"Route {chr(65 + n)}")[:40]
        thesis = str(entry.get("thesis") or entry["spec"].get("thesis") or "")[:2000]
        out.append((label, thesis, entry["spec"]))
    if not out:
        raise llm.LLMError("model returned no usable route specifications")
    return out


def _validate_specs(raw: list[tuple[str, str, dict]]) -> tuple[list[tuple[str, str, StrategySpec]], list[str]]:
    accepted: list[tuple[str, str, StrategySpec]] = []
    errors: list[str] = []
    for label, thesis, spec_dict in raw:
        try:
            accepted.append((label, thesis, StrategySpec.model_validate(spec_dict)))
        except ValidationError as exc:
            detail = "; ".join(
                f"{'.'.join(str(p) for p in e['loc'])}: {e['msg']}" for e in exc.errors()[:8]
            )
            errors.append(f"{label}: {detail}")
    return accepted, errors


def generate_routes(
    session: Session,
    agent: StrategyAgent,
    *,
    count: int = 3,
    instruction: str = "",
) -> list[AgentRoute]:
    """Generate, compile, validate and persist candidate routes for this agent."""
    profile = (
        session.get(AgentProfileVersion, agent.active_profile_version_id)
        if agent.active_profile_version_id
        else None
    )
    profile_data = profile_as_dict(profile) if profile else {}
    controls = _controls(profile)
    symbols = profile_data.get("markets") or []
    venues = profile_data.get("venues") or ["hyperliquid"]

    raw: list[tuple[str, str, dict]] = []
    origin = "template"
    if llm.available():
        prompt = (
            f"The user's goal, in their own words:\n\n{agent.goal_text}\n\n"
            f"Your structured interpretation of it:\n{json.dumps(profile_data, indent=2, default=str)}\n"
        )
        if controls:
            prompt += (
                "\nHard limits set by the user — no route may exceed any of these:\n"
                f"{json.dumps(controls, indent=2)}\n"
            )
        if instruction:
            prompt += f"\nAdditional instruction for this generation:\n{instruction}\n"
        prompt += f"\nProduce exactly {count} meaningfully different routes."
        try:
            completion = llm.complete(
                session, agent, system=ROUTE_SYSTEM, user=prompt,
                operation="routes", max_tokens=32000,
            )
            raw = _parse_routes(llm.extract_json(completion.text))
            accepted, errors = _validate_specs(raw)
            # One repair attempt, with the exact validation failures handed back.
            # A spec that still fails after being shown precisely what was wrong
            # is a genuine failure, not something to keep paying to retry.
            if errors and len(accepted) < count:
                repair = (
                    f"{prompt}\n\nYour previous answer failed schema validation:\n"
                    + "\n".join(f"- {e}" for e in errors)
                    + "\n\nReturn the full corrected JSON object. Fix only what failed."
                )
                completion = llm.complete(
                    session, agent, system=ROUTE_SYSTEM, user=repair,
                    operation="routes", max_tokens=32000,
                )
                repaired, _ = _validate_specs(_parse_routes(llm.extract_json(completion.text)))
                if len(repaired) > len(accepted):
                    accepted = repaired
            if accepted:
                origin = "ai"
                raw = [(label, thesis, spec.model_dump(mode="json")) for label, thesis, spec in accepted]
            else:
                raw = []
        except (llm.LLMUnavailable, llm.LLMError):
            raw = []

    if not raw:
        raw = _template_specs(symbols or _default_symbols(session, venues), venues, controls)
        origin = "template"

    accepted, _ = _validate_specs(raw)
    created: list[AgentRoute] = []
    for label, thesis, spec in accepted[:count]:
        compiled = compile_spec(spec)
        report = validate_route(session, compiled, controls)
        route = AgentRoute(
            agent_id=agent.id, label=label, thesis=thesis or spec.thesis,
            derivation=origin,
        )
        session.add(route)
        session.flush()
        version = AgentRouteVersion(
            route_id=route.id, version=1,
            spec_json=json.dumps(spec.model_dump(mode="json"), sort_keys=True, separators=(",", ":")),
            spec_hash=compiled.spec_hash,
            compiler_version=compiled.compiler_version,
            validation_status=report.status,
            validation_json=json.dumps(report.as_dict(), default=str),
            unsupported_json=json.dumps(report.unsupported + report.approximations),
            change_summary="initial proposal",
            created_by=origin if origin == "ai" else "fallback",
        )
        session.add(version)
        session.flush()
        route.latest_version_id = version.id
        session.add(route)
        created.append(route)

    if created and agent.status in {"draft", "profiling"}:
        agent.status = "routing"
    agent.updated_at = utcnow()
    session.add(agent)
    return created


def revise_route(
    session: Session, agent: StrategyAgent, route: AgentRoute, instruction: str
) -> AgentRouteVersion:
    """Apply a conversational change as a NEW immutable version of the route.

    Never edits the existing version. "Make Route A more conservative" produces
    Route A v2; v1 remains exactly as it was tested and, if it was approved,
    exactly as it is running.
    """
    current = session.get(AgentRouteVersion, route.latest_version_id)
    if current is None:
        raise ValueError("route has no version to revise")
    spec_dict = json.loads(current.spec_json)
    profile = (
        session.get(AgentProfileVersion, agent.active_profile_version_id)
        if agent.active_profile_version_id
        else None
    )
    controls = _controls(profile)

    revised: Optional[StrategySpec] = None
    created_by = "fallback"
    if llm.available():
        prompt = (
            "Here is the current StrategySpec for this route:\n\n"
            f"{json.dumps(spec_dict, indent=2)}\n\n"
            f"The user asks for this change:\n{instruction}\n\n"
        )
        if controls:
            prompt += f"Hard limits that still apply:\n{json.dumps(controls, indent=2)}\n\n"
        prompt += (
            'Return ONLY {"routes": [{"label": "revised", "thesis": "...", "spec": {...}}]} '
            "containing the single revised spec. Change only what the user asked for; "
            "leave everything else byte-identical."
        )
        try:
            completion = llm.complete(
                session, agent, system=ROUTE_SYSTEM, user=prompt,
                operation="revise", max_tokens=32000,
            )
            accepted, _ = _validate_specs(_parse_routes(llm.extract_json(completion.text)))
            if accepted:
                revised, created_by = accepted[0][2], "ai"
        except (llm.LLMUnavailable, llm.LLMError):
            revised = None

    if revised is None:
        # Without a provider we cannot honour an arbitrary instruction. Recording
        # the request against an unchanged spec would imply a change that did not
        # happen, so refuse instead.
        raise llm.LLMUnavailable(
            "revising a route needs a model provider, which is not configured on "
            "this deployment"
        )

    compiled = compile_spec(revised)
    if compiled.spec_hash == current.spec_hash:
        return current  # nothing material changed; don't mint an identical version

    report = validate_route(session, compiled, controls)
    version = AgentRouteVersion(
        route_id=route.id,
        version=current.version + 1,
        spec_json=json.dumps(revised.model_dump(mode="json"), sort_keys=True, separators=(",", ":")),
        spec_hash=compiled.spec_hash,
        compiler_version=compiled.compiler_version,
        validation_status=report.status,
        validation_json=json.dumps(report.as_dict(), default=str),
        unsupported_json=json.dumps(report.unsupported + report.approximations),
        change_summary=instruction[:500],
        created_by=created_by,
    )
    session.add(version)
    session.flush()
    route.latest_version_id = version.id
    session.add(route)
    return version
