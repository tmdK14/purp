"""Emergency exit loop (Plan 3 item 6)."""
from decimal import Decimal

from app.runner import ExitContext, ExitStatus, plan_next_exit


def _ctx(**over) -> ExitContext:
    base = dict(
        reconciled_position=Decimal("0.5"), normal_slippage_bps=Decimal("30"),
        max_emergency_slippage_bps=Decimal("150"), attempt_number=0,
        reference_price=Decimal("2000.00"), size_decimals=4, price_decimals=2,
        book_is_fresh=True, signer_available=True, unknown_order_outstanding=False,
    )
    base.update(over)
    return ExitContext(**base)


def test_flat_position_is_complete():
    r = plan_next_exit(_ctx(reconciled_position=Decimal("0")))
    assert r.status == ExitStatus.COMPLETE
    assert r.plan is None


def test_unknown_order_blocks_flattening():
    r = plan_next_exit(_ctx(unknown_order_outstanding=True))
    assert r.status == ExitStatus.BLOCKED
    assert r.plan is None
    assert "unknown" in r.reason.lower()


def test_signer_unavailable_blocks_without_bypass():
    r = plan_next_exit(_ctx(signer_available=False))
    assert r.status == ExitStatus.BLOCKED
    assert r.plan is None
    assert "signing" in r.reason.lower()


def test_stale_book_blocks_submission():
    r = plan_next_exit(_ctx(book_is_fresh=False))
    assert r.status == ExitStatus.BLOCKED
    assert r.plan is None


def test_healthy_case_prepares_bounded_reduce_only_plan():
    r = plan_next_exit(_ctx(attempt_number=2))
    assert r.status == ExitStatus.INCOMPLETE
    assert r.plan is not None
    assert r.plan.reduce_only is True
    assert r.plan.slippage_bps <= Decimal("150")


def test_retry_delay_backs_off_and_is_capped():
    d0 = plan_next_exit(_ctx(signer_available=False, attempt_number=0)).retry_delay_ms
    d3 = plan_next_exit(_ctx(signer_available=False, attempt_number=3)).retry_delay_ms
    dbig = plan_next_exit(_ctx(signer_available=False, attempt_number=50)).retry_delay_ms
    assert d3 > d0
    assert dbig <= 30000


def test_widening_never_exceeds_ceiling_across_attempts():
    for attempt in range(0, 50):
        r = plan_next_exit(_ctx(attempt_number=attempt))
        if r.plan is not None:
            assert r.plan.slippage_bps <= Decimal("150")
