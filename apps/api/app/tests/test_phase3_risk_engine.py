"""Phase 3 ordered risk engine: ordering, persistence, timing.

These tests pin the four load-bearing behaviours of the engine:

* the 25 rules run in the exact order of :data:`RULES` and stop at the first
  rejection, and ``rules_evaluated`` records exactly the rules that ran;
* a :class:`RiskDecision` row is persisted for approval *and* rejection, links
  the intent, and refuses a duplicate with a typed error;
* per-rule timings are recorded (present, non-negative, parseable) but never
  change the outcome;
* two identical ``(context, plan)`` pairs produce field-for-field identical
  evaluations apart from the timing numbers.

The context is duck-typed via ``SimpleNamespace`` (the rules read attributes,
never a concrete class), mirroring ``test_phase3_risk_rules``. ``context.market``
is a real :class:`BookQuote` because the engine snapshots it into the persisted
JSON payload.
"""
from __future__ import annotations

from datetime import datetime, timezone
from decimal import Decimal
from types import SimpleNamespace

import pytest
from sqlalchemy import create_engine
from sqlmodel import Session, SQLModel, select

from app import models as _legacy_models  # noqa: F401 - registers strategy_agents
from app.v1.execution.model import BookQuote
from app.v1.models import RiskDecision, TradeIntent, VaultRiskLimits, VaultRiskState
from app.v1.money import q
from app.v1.risk.codes import RiskRejectionCode
from app.v1.risk.engine import (
    DuplicateDecisionError,
    RiskEvaluation,
    evaluate,
    persist_decision,
)
from app.v1 import metrics_timing


NOW = datetime(2026, 7, 23, 12, 0, 0, tzinfo=timezone.utc)

_ALL_RULE_NAMES = [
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


def _rule_names(evaluation: RiskEvaluation) -> list[str]:
    """The recorded rule-name sequence, ignoring the trailing book-meta entry."""
    return [entry["rule"] for entry in evaluation.rules_evaluated if "rule" in entry]


def _limits(**over) -> VaultRiskLimits:
    defaults = dict(
        vault_id=1,
        max_leverage=Decimal("100"),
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
        allowed_markets=["BTC-PERP"],   # non-empty: rule_market_allowed is deny-all when empty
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


def _book() -> BookQuote:
    return BookQuote(
        bid=Decimal("99.9"),
        ask=Decimal("100.1"),
        mark=Decimal("100"),
        recent_volume=Decimal("1000000"),
        synthetic=False,
    )


@pytest.fixture()
def context_factory():
    def build(**kwargs):
        nested: dict[str, dict] = {p: {} for p in ("limits", "state")}
        top: dict = {}
        for key, value in kwargs.items():
            if "__" in key:
                prefix, field = key.split("__", 1)
                nested[prefix][field] = value
            else:
                top[key] = value

        limits = _limits(**nested["limits"])
        state = _state(**nested["state"])
        defaults = dict(
            principal=SimpleNamespace(scopes=frozenset({"orders:write"})),
            deployment=SimpleNamespace(status="running"),
            agent=SimpleNamespace(status="restricted_live"),
            vault=SimpleNamespace(status="active"),
            limits=limits,
            state=state,
            nav=Decimal("10000"),
            cash_balance=Decimal("10000"),
            positions={},
            market=_book(),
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
    from app.v1.risk.rules import IntentPlan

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


@pytest.fixture()
def session():
    engine = create_engine("sqlite://")
    SQLModel.metadata.create_all(engine)
    with Session(engine) as open_session:
        yield open_session


def _make_intent(session: Session, **over) -> TradeIntent:
    defaults = dict(
        agent_id=1,
        agent_version_id=1,
        deployment_id=1,
        vault_id=1,
        client_intent_id="ci-engine",
        idempotency_key="ik-engine",
        market="BTC-PERP",
        side="long",
        action="open",
        status="validating",
    )
    defaults.update(over)
    intent = TradeIntent(**defaults)
    session.add(intent)
    session.commit()
    session.refresh(intent)
    return intent


# --- ordering -------------------------------------------------------------


def test_approved_runs_all_rules_in_order(context_factory, plan_factory):
    evaluation = evaluate(context_factory(), plan_factory())
    assert evaluation.approved is True
    assert evaluation.code is None
    assert evaluation.rejected_rule == ""
    assert _rule_names(evaluation) == _ALL_RULE_NAMES
    assert all(entry["passed"] for entry in evaluation.rules_evaluated if "rule" in entry)


def test_stops_at_first_rejection(context_factory, plan_factory):
    # Deployment not running rejects at rule 4; nothing after it may run.
    evaluation = evaluate(
        context_factory(deployment=SimpleNamespace(status="stopped")), plan_factory()
    )
    assert evaluation.approved is False
    assert evaluation.code is RiskRejectionCode.DEPLOYMENT_NOT_RUNNING
    assert evaluation.rejected_rule == "rule_deployment_running"
    names = _rule_names(evaluation)
    assert names == _ALL_RULE_NAMES[:4]
    assert "rule_agent_not_paused" not in names


def test_rejected_rule_is_last_recorded(context_factory, plan_factory):
    evaluation = evaluate(
        context_factory(vault=SimpleNamespace(status="paused")), plan_factory()
    )
    assert evaluation.rejected_rule == "rule_vault_not_paused"
    assert _rule_names(evaluation)[-1] == "rule_vault_not_paused"
    assert evaluation.rules_evaluated[-2]["passed"] is False


# --- NAV<=0 safety (requirement 6) ---------------------------------------


def test_nav_nonpositive_rejected_by_rule13_before_exposure(context_factory, plan_factory):
    # Even with an exposure cap that WOULD reject, rule 13 must reject first.
    context = context_factory(
        nav=Decimal("0"),
        limits__max_position_notional=Decimal("1"),
    )
    evaluation = evaluate(context, plan_factory(notional=Decimal("100000")))
    assert evaluation.approved is False
    assert evaluation.rejected_rule == "rule_nav_available"
    assert evaluation.code is RiskRejectionCode.INVALID_ORDER
    names = _rule_names(evaluation)
    assert names[-1] == "rule_nav_available"
    # No exposure rule ran.
    assert "rule_max_position" not in names
    assert "rule_max_leverage" not in names


# --- timing ---------------------------------------------------------------


def test_per_rule_timings_present_and_parseable(context_factory, plan_factory):
    evaluation = evaluate(context_factory(), plan_factory())
    for entry in evaluation.rules_evaluated:
        if "rule" not in entry:
            continue
        ms = Decimal(entry["ms"])
        assert ms >= 0
    total = Decimal(str(evaluation.evaluation_ms))
    assert total >= 0


def test_timing_does_not_change_outcome(context_factory, plan_factory):
    a = evaluate(context_factory(), plan_factory())
    b = evaluate(context_factory(), plan_factory())
    assert a.approved == b.approved
    assert _rule_names(a) == _rule_names(b)


# --- determinism ----------------------------------------------------------


def _strip_ms(evaluation: RiskEvaluation) -> list[dict]:
    stripped = []
    for entry in evaluation.rules_evaluated:
        if "rule" in entry:
            stripped.append({"rule": entry["rule"], "passed": entry["passed"]})
        else:
            stripped.append(entry)
    return stripped


def test_identical_inputs_are_deterministic_except_timing(context_factory, plan_factory):
    a = evaluate(context_factory(), plan_factory())
    b = evaluate(context_factory(), plan_factory())
    assert a.approved == b.approved
    assert a.code == b.code
    assert a.message == b.message
    assert a.limit_value == b.limit_value
    assert a.requested_value == b.requested_value
    assert a.rejected_rule == b.rejected_rule
    assert _strip_ms(a) == _strip_ms(b)


# --- book snapshot --------------------------------------------------------


def test_book_snapshot_persisted_in_rules_evaluated(context_factory, plan_factory):
    evaluation = evaluate(context_factory(), plan_factory())
    meta = [e for e in evaluation.rules_evaluated if "book" in e]
    assert len(meta) == 1
    book = meta[0]["book"]
    assert book["mark"] == "100.000000000000000000"
    assert book["synthetic"] is False


# --- persistence ----------------------------------------------------------


def test_decision_persisted_on_approval(session, context_factory, plan_factory):
    intent = _make_intent(session)
    evaluation = evaluate(context_factory(), plan_factory())
    decision = persist_decision(session, intent, evaluation)

    assert decision.id is not None
    assert decision.decision == "approved"
    assert decision.reason_code == ""
    assert decision.trade_intent_id == intent.id
    assert intent.risk_decision_id == decision.id
    assert intent.status == "approved"
    assert intent.processed_at is not None

    stored = session.exec(
        select(RiskDecision).where(RiskDecision.trade_intent_id == intent.id)
    ).one()
    assert stored.id == decision.id
    assert any("book" in e for e in stored.rules_evaluated)


def test_decision_persisted_on_rejection(session, context_factory, plan_factory):
    intent = _make_intent(session)
    evaluation = evaluate(
        context_factory(vault=SimpleNamespace(status="paused")), plan_factory()
    )
    decision = persist_decision(session, intent, evaluation)

    assert decision.decision == "rejected"
    assert decision.reason_code == "VAULT_PAUSED"
    assert decision.rejected_rule == "rule_vault_not_paused"
    assert intent.status == "rejected"
    assert intent.risk_decision_id == decision.id
    assert intent.processed_at is not None


def test_quantitative_rejection_persists_limit_and_requested(
    session, context_factory, plan_factory
):
    intent = _make_intent(session)
    context = context_factory(limits__max_order_notional=Decimal("50"))
    evaluation = evaluate(context, plan_factory(notional=Decimal("100")))
    decision = persist_decision(session, intent, evaluation)

    assert decision.reason_code == "MAX_ORDER_EXCEEDED"
    assert decision.limit_value == q(Decimal("50"))
    assert decision.requested_value == q(Decimal("100"))


def test_duplicate_decision_refused(session, context_factory, plan_factory):
    intent = _make_intent(session)
    evaluation = evaluate(context_factory(), plan_factory())
    persist_decision(session, intent, evaluation)

    with pytest.raises(DuplicateDecisionError) as excinfo:
        persist_decision(session, intent, evaluation)
    assert excinfo.value.trade_intent_id == intent.id

    # Exactly one decision row survives; the intent status is untouched.
    rows = session.exec(
        select(RiskDecision).where(RiskDecision.trade_intent_id == intent.id)
    ).all()
    assert len(rows) == 1


def test_concurrent_duplicate_decision_raises_typed_error(
    session, context_factory, plan_factory, monkeypatch
):
    """Two workers racing past the pre-check must both see the typed error.

    ``persist_decision``'s SELECT pre-check is a TOCTOU gap: a second writer
    can land its ``RiskDecision`` row between the pre-check and the flush.
    That is simulated here by making the pre-check itself blind to a row that
    already exists -- the exact state a losing worker observes -- and pinning
    that the mutating ``flush()`` still surfaces the typed
    ``DuplicateDecisionError``, never a raw ``IntegrityError``.
    """
    intent = _make_intent(session)
    evaluation = evaluate(context_factory(), plan_factory())

    # A concurrent worker's decision, already durable before ours flushes.
    winner = RiskDecision(
        trade_intent_id=intent.id,
        decision="approved",
        reason_code="",
    )
    session.add(winner)
    session.flush()

    # Blind the pre-check to the winner's row -- reproducing the race window
    # where our SELECT ran (and saw nothing) just before the winner committed.
    real_exec = session.exec

    def blind_precheck(statement, *args, **kwargs):
        if "risk_decisions" in str(statement).lower():
            class _Empty:
                def one_or_none(self):
                    return None

            return _Empty()
        return real_exec(statement, *args, **kwargs)

    monkeypatch.setattr(session, "exec", blind_precheck)

    # Captured up front: persist_decision documents that it never rolls back
    # on this path, so `intent`'s attributes are left expired inside a
    # transaction the session itself now considers deactive. A real caller
    # must roll back before touching `intent` (or `session`) again; reading
    # `intent.id` after the raise, before that rollback, is exactly the
    # trap the docstring warns about.
    intent_id = intent.id

    with pytest.raises(DuplicateDecisionError) as excinfo:
        persist_decision(session, intent, evaluation)
    assert excinfo.value.trade_intent_id == intent_id


# --- metrics_timing helper ------------------------------------------------


def test_stage_timer_records_ordered_durations():
    timer = metrics_timing.StageTimer()
    with timer.measure("first"):
        pass
    with timer.measure("second"):
        pass
    durations = timer.durations_ms()
    assert [name for name, _ in durations] == ["first", "second"]
    assert all(ms >= 0 for _, ms in durations)
    assert timer.total_ms() >= 0


def test_snapshot_aggregates_across_calls():
    metrics_timing.reset_metrics()
    timer = metrics_timing.StageTimer(namespace="unit", aggregate=True)
    with timer.measure("stage"):
        pass
    with timer.measure("stage"):
        pass
    snap = metrics_timing.snapshot()
    assert snap["unit.stage"]["count"] == 2
    assert Decimal(snap["unit.stage"]["total_ms"]) >= 0
    metrics_timing.reset_metrics()
