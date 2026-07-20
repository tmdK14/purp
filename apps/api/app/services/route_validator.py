"""Check a compiled route against reality before anyone is asked to approve it.

Three separate questions, deliberately not collapsed into one score:

* Can we actually get this data?  (coverage)
* Does it obey the limits the user set and the ones the platform enforces? (risk)
* Did the compiler support what was asked, or only approximate it? (fidelity)

A route can be perfectly valid and still be untestable for want of history. The
report says which, because "invalid" and "we don't have the data yet" call for
completely different responses from the user.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone

from sqlmodel import Session, select

from ..models import Market, MarketSnapshot, TrackedWallet, Venue as VenueModel
from ..schemas.strategy_spec import DataSource, StrategySpec, Timeframe, Venue
from .strategy_compiler import CompiledStrategy

_TIMEFRAME_SECONDS: dict[Timeframe, int] = {
    Timeframe.m1: 60, Timeframe.m5: 300, Timeframe.m15: 900,
    Timeframe.h1: 3600, Timeframe.h4: 14400, Timeframe.d1: 86400,
}

VALIDATOR_VERSION = "route-validator-v1"

# Platform ceilings. These bound what any agent may request regardless of what
# the user asks for or the model proposes — §20's "the AI cannot bypass hard
# risk controls" is enforced here and again in the runtime, not just in the UI.
HARD_MAX_LEVERAGE = 10.0
HARD_MAX_DAILY_LOSS_PCT = 0.25
HARD_MAX_DRAWDOWN_PCT = 0.50
HARD_MAX_POSITION_FRACTION = 0.50

# Which data families each venue can actually serve today. Asking Lighter for
# orderbook depth is not an error in the spec — it is a capability gap, and the
# user is told which venue is the constraint.
_VENUE_SOURCES: dict[Venue, set[DataSource]] = {
    Venue.hyperliquid: {
        DataSource.market_price, DataSource.funding, DataSource.open_interest,
        DataSource.orderbook, DataSource.trade_flow, DataSource.wallet_positions,
        DataSource.wallet_fills, DataSource.wallet_scores,
    },
    Venue.lighter: {
        DataSource.market_price, DataSource.funding, DataSource.open_interest,
        DataSource.wallet_positions, DataSource.wallet_fills, DataSource.wallet_scores,
    },
}

# Families with no collector yet. Declared rather than silently accepted so a
# route that leans on them is marked degraded instead of quietly never firing.
_NOT_YET_COLLECTED: set[DataSource] = {DataSource.news, DataSource.document}


@dataclass
class ValidationIssue:
    code: str
    message: str
    # error blocks approval; warning does not.
    severity: str = "error"
    field_path: str = ""

    def as_dict(self) -> dict:
        return {
            "code": self.code, "message": self.message,
            "severity": self.severity, "field": self.field_path,
        }


@dataclass
class ValidationReport:
    status: str = "valid"  # valid | approximated | invalid
    issues: list[ValidationIssue] = field(default_factory=list)
    unsupported: list[str] = field(default_factory=list)
    approximations: list[str] = field(default_factory=list)
    coverage: dict = field(default_factory=dict)
    resolved_symbols: list[str] = field(default_factory=list)
    validator_version: str = VALIDATOR_VERSION

    @property
    def ok(self) -> bool:
        return self.status != "invalid"

    def add(self, code: str, message: str, severity: str = "error", field_path: str = "") -> None:
        self.issues.append(ValidationIssue(code, message, severity, field_path))

    def as_dict(self) -> dict:
        return {
            "status": self.status,
            "issues": [i.as_dict() for i in self.issues],
            "unsupported": self.unsupported,
            "approximations": self.approximations,
            "coverage": self.coverage,
            "resolved_symbols": self.resolved_symbols,
            "validator_version": self.validator_version,
        }


def _check_risk(spec: StrategySpec, controls: dict, report: ValidationReport) -> None:
    portfolio, sizing = spec.portfolio, spec.sizing

    if sizing.max_leverage > HARD_MAX_LEVERAGE:
        report.add(
            "leverage_over_platform_cap",
            f"max_leverage {sizing.max_leverage} exceeds the platform cap of {HARD_MAX_LEVERAGE}",
            field_path="sizing.max_leverage",
        )
    if portfolio.max_daily_loss_pct > HARD_MAX_DAILY_LOSS_PCT:
        report.add(
            "daily_loss_over_platform_cap",
            f"max_daily_loss_pct {portfolio.max_daily_loss_pct} exceeds the platform cap "
            f"of {HARD_MAX_DAILY_LOSS_PCT}",
            field_path="portfolio.max_daily_loss_pct",
        )
    if portfolio.max_drawdown_pct > HARD_MAX_DRAWDOWN_PCT:
        report.add(
            "drawdown_over_platform_cap",
            f"max_drawdown_pct {portfolio.max_drawdown_pct} exceeds the platform cap "
            f"of {HARD_MAX_DRAWDOWN_PCT}",
            field_path="portfolio.max_drawdown_pct",
        )
    if sizing.fraction > HARD_MAX_POSITION_FRACTION:
        report.add(
            "position_fraction_over_platform_cap",
            f"per-position fraction {sizing.fraction} exceeds the platform cap "
            f"of {HARD_MAX_POSITION_FRACTION}",
            field_path="sizing.fraction",
        )

    # The user's own controls are a ceiling too. A model that proposes 5x when the
    # user asked for 2x is not offering an option — it is ignoring an instruction.
    limits = (
        ("max_leverage", sizing.max_leverage, "sizing.max_leverage"),
        ("max_daily_loss_pct", portfolio.max_daily_loss_pct, "portfolio.max_daily_loss_pct"),
        ("max_drawdown_pct", portfolio.max_drawdown_pct, "portfolio.max_drawdown_pct"),
        ("per_trade_fraction", sizing.fraction, "sizing.fraction"),
    )
    for key, proposed, path in limits:
        ceiling = controls.get(key)
        if isinstance(ceiling, (int, float)) and proposed > ceiling:
            report.add(
                "exceeds_user_control",
                f"{path} is {proposed}, above the {ceiling} you set for {key}",
                field_path=path,
            )

    # The runtime evaluates the newest bar each cycle. If a cycle covers more
    # than one bar, the bars in between are never evaluated — and a crossing
    # that happened in one of them is silently missed. That presents as a
    # strategy that "doesn't trade much" rather than as a defect, so it is
    # called out here rather than left to be discovered in production.
    timeframes = [r.timeframe for r in spec.data_requirements if r.timeframe is not None]
    if timeframes:
        bar_seconds = min(_TIMEFRAME_SECONDS[t] for t in timeframes)
        if spec.evaluation_interval_seconds > bar_seconds:
            report.add(
                "evaluation_slower_than_bars",
                f"evaluating every {spec.evaluation_interval_seconds}s but reading "
                f"{bar_seconds}s bars: signals in the bars between runs will not be seen",
                severity="warning",
                field_path="evaluation_interval_seconds",
            )

    direction = controls.get("direction")
    if direction in {"long_only", "short_only"} and spec.portfolio.direction.value != direction:
        report.add(
            "direction_conflicts_with_control",
            f"route is {spec.portfolio.direction.value} but you selected {direction}",
            field_path="portfolio.direction",
        )


def _check_venues(spec: StrategySpec, report: ValidationReport) -> None:
    requested = {r.source for r in spec.data_requirements}
    for venue in spec.execution.venues:
        missing = requested - _VENUE_SOURCES[venue] - _NOT_YET_COLLECTED
        for source in sorted(missing, key=lambda s: s.value):
            report.add(
                "source_unavailable_on_venue",
                f"{venue.value} does not provide {source.value}",
                severity="warning" if len(spec.execution.venues) > 1 else "error",
                field_path="data_requirements",
            )

    for source in sorted(requested & _NOT_YET_COLLECTED, key=lambda s: s.value):
        report.unsupported.append(
            f"{source.value}: no collector yet — rules depending on it never evaluate true"
        )
        # A required-but-uncollectable family makes the route inert. That is an
        # error, not a warning: it would otherwise present as a strategy that
        # merely found no opportunities.
        required = any(
            r.required for r in spec.data_requirements if r.source is source
        )
        report.add(
            "source_not_collected",
            f"{source.value} is not collected yet",
            severity="error" if required else "warning",
            field_path="data_requirements",
        )


def _check_coverage(session: Session, spec: StrategySpec, report: ValidationReport) -> None:
    """Confirm the named markets exist and carry enough history to test."""
    venue_slugs = [v.value for v in spec.execution.venues]
    venue_ids = [
        v.id for v in session.exec(select(VenueModel).where(VenueModel.slug.in_(venue_slugs))).all()
    ]
    if not venue_ids:
        report.add(
            "venue_not_collected",
            f"no collected data for venue(s): {', '.join(venue_slugs)}",
            field_path="execution.venues",
        )
        return

    wanted = [s for s in spec.universe.symbols if s not in set(spec.universe.exclude_symbols)]
    query = select(Market).where(Market.venue_id.in_(venue_ids), Market.is_active == True)  # noqa: E712
    markets = session.exec(query).all()
    by_base = {m.base_asset.upper(): m for m in markets if m.base_asset}
    by_symbol = {m.symbol.upper(): m for m in markets}

    resolved: list[str] = []
    for symbol in wanted:
        market = by_base.get(symbol) or by_symbol.get(symbol)
        if market is None:
            report.add(
                "market_not_found",
                f"{symbol} is not an active market on {', '.join(venue_slugs)}",
                field_path="universe.symbols",
            )
        else:
            resolved.append(symbol)
    report.resolved_symbols = resolved

    if not wanted:
        report.add(
            "empty_universe",
            "no symbols specified; the route would be assigned markets automatically",
            severity="warning",
            field_path="universe.symbols",
        )

    # History depth. A route needing 200 hourly bars cannot be tested against
    # eight hours of snapshots, and saying so up front is kinder than returning
    # a confident-looking result computed from nothing.
    horizon = max(
        (r.lookback_periods for r in spec.data_requirements if r.required), default=100
    )
    for symbol in resolved:
        market = by_base.get(symbol) or by_symbol.get(symbol)
        oldest = session.exec(
            select(MarketSnapshot.timestamp)
            .where(MarketSnapshot.market_id == market.id)
            .order_by(MarketSnapshot.timestamp.asc())
            .limit(1)
        ).first()
        count = len(
            session.exec(
                select(MarketSnapshot.id).where(MarketSnapshot.market_id == market.id).limit(horizon)
            ).all()
        )
        history_days = (
            (datetime.now(timezone.utc) - _aware(oldest)).total_seconds() / 86400 if oldest else 0.0
        )
        report.coverage[symbol] = {
            "snapshots": count,
            "history_days": round(history_days, 2),
            "sufficient": count >= horizon,
        }
        if count < horizon:
            report.add(
                "insufficient_history",
                f"{symbol} has {count} snapshots; this route needs {horizon} to evaluate",
                severity="warning",
                field_path="data_requirements",
            )

    if DataSource.wallet_positions in {r.source for r in spec.data_requirements}:
        tracked = len(session.exec(select(TrackedWallet.id).where(TrackedWallet.is_active == True)).all())  # noqa: E712
        report.coverage["tracked_wallets"] = tracked
        if tracked == 0:
            report.add(
                "no_tracked_wallets",
                "this route reads wallet signals but no wallets are currently tracked",
                field_path="data_requirements",
            )


def _aware(value: datetime) -> datetime:
    return value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value


def validate_route(
    session: Session, compiled: CompiledStrategy, controls: dict | None = None
) -> ValidationReport:
    """Full pre-approval check. Never raises on a bad route — it reports."""
    report = ValidationReport()
    spec = compiled.spec

    _check_risk(spec, controls or {}, report)
    _check_venues(spec, report)
    try:
        _check_coverage(session, spec, report)
    except Exception as exc:  # noqa: BLE001
        # A coverage lookup failure must not masquerade as a strategy defect.
        report.add(
            "coverage_check_failed",
            f"could not verify data coverage: {type(exc).__name__}",
            severity="warning",
        )

    report.approximations.extend(compiled.notes)

    if any(i.severity == "error" for i in report.issues):
        report.status = "invalid"
    elif report.approximations or report.unsupported:
        report.status = "approximated"
    else:
        report.status = "valid"
    return report
