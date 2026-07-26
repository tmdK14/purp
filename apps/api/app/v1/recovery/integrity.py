"""Read-only recovery integrity suite (Phase 6 WS4 Task A).

Owner-mandated: nothing in this module ever writes. Every check only
``select(...)``/``session.get``/``session.exec``-es and returns structured
``Finding`` objects. It is safe to point ``run_integrity`` at *any* SQLModel
``Session`` -- including one opened against a freshly restored temporary
database -- because a run can never mutate what it inspects.

The suite is the union of:

* the existing WS2 read-only diagnostics (``reconciliation_diagnostics``),
  every one of which is already pure (see that module's docstring), and
* the new read-only checks defined below.

Every finding carries a stable ``code`` whose severity and scope come from the
single-source-of-truth catalogs (``SEVERITY_CATALOG`` / ``SCOPE_CATALOG``), and
a ``recommended_action`` that names the authoritative record per the recovery
hierarchy (higher wins; never edit the ledger to match a derived view; derived
views are rebuilt forward):

    immutable ledger
      > confirmed paper transactions
        > share ledger / balances
          > positions / fills
            > derived NAV snapshots
              > cached projections
"""
from __future__ import annotations

import time
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from enum import StrEnum
from typing import TYPE_CHECKING

from sqlmodel import Session, select

from ...models import AuditEvent
from ..money import q
from ..reconciliation_diagnostics import (
    ALL_CHECKS,
    DiagnosticCheck,
    Mismatch,
    all_vaults,
    run_diagnostics,
)
from ..models import (
    FeatureFlagOverride,
    FeeAccrual,
    IdempotencyRecord,
    Vault,
)
from ..vaults.invariants import _check_nav_components, _check_vault_cash

if TYPE_CHECKING:  # pragma: no cover - typing only
    from ...config import Settings


# ---------------------------------------------------------------------------
# Severity and the Finding value object
# ---------------------------------------------------------------------------


class Severity(StrEnum):
    critical = "critical"
    high = "high"
    medium = "medium"
    low = "low"
    info = "info"


# A ``StrEnum`` compares as its string value, which is *not* severity order, so
# a numeric rank is kept separately for the ``ok`` computation below.
_SEVERITY_RANK: dict[Severity, int] = {
    Severity.critical: 4,
    Severity.high: 3,
    Severity.medium: 2,
    Severity.low: 1,
    Severity.info: 0,
}

# A finding at or above this rank clears ``ok``. Owner rule: ``ok`` is True iff
# there are no critical and no high findings.
_OK_BLOCKING_RANK = _SEVERITY_RANK[Severity.high]


@dataclass(frozen=True)
class Finding:
    """One machine-readable integrity finding.

    ``target`` is ``{"kind": str, "id": int | str | None}``. ``expected`` and
    ``actual`` are free-form strings so the redacting reporter can coarsen the
    numeric magnitudes and address-like tokens they may contain; the
    non-sensitive fields (code, severity, scope, target.kind,
    recommended_action) always survive redaction.
    """

    code: str
    severity: Severity
    scope: str  # "global" | "vault" | "agent" | "market" | "accounting-period"
    target: dict
    expected: str
    actual: str
    recommended_action: str


# ---------------------------------------------------------------------------
# Catalogs -- the single source of truth for every stable code.
# ---------------------------------------------------------------------------

# Recovery-hierarchy remediation prose. Each names the authoritative record and
# says, explicitly, never to edit the ledger to match a derived view.
_ACT_LEDGER_CASH = (
    "The immutable transaction and settlement ledger is authoritative for cash. "
    "Investigate the discrepancy and rebuild the derived cash_balance from the "
    "ledger; never edit ledger entries to match a cached balance."
)
_ACT_NAV = (
    "NAV snapshots are a derived view. Rebuild the snapshot from the "
    "authoritative components (ledger, positions/fills, share balances) going "
    "forward; never edit the ledger to match a derived NAV."
)
_ACT_PAPER_LEDGER = (
    "The paper-balance entry ledger is authoritative. Rebuild the cached "
    "PaperBalance total from its ledger entries; never edit ledger entries to "
    "match the cached balance."
)
_ACT_PAPER_NEGATIVE = (
    "The confirmed paper-balance ledger is authoritative. A negative derived "
    "balance means a missing or erroneous entry -- reconcile against the entry "
    "ledger; never overwrite the ledger to hide it."
)
_ACT_POSITION = (
    "Positions and fills outrank derived NAV. Recompute the position's derived "
    "fields from its confirmed fills; never alter fills to satisfy a cached field."
)
_ACT_ORDER = (
    "Confirmed fills are authoritative. Rebuild the order's cached totals from "
    "its fills; never edit fills to match a cached total."
)
_ACT_SHARE_NEGATIVE = (
    "The share ledger/balances are authoritative for ownership. A negative "
    "balance indicates ledger corruption -- reconcile against the share ledger; "
    "never mint or edit shares to mask it."
)
_ACT_VAULT_SHARES = (
    "Per-investor share balances (the share ledger) are authoritative. Rebuild "
    "the vault's cached total_shares from the sum of balances; never edit "
    "balances to match the cached total."
)
_ACT_FEE_SPLIT = (
    "The confirmed fee-accrual gross amount is authoritative. Recompute the "
    "developer/protocol split from the gross fee; never edit the gross fee to "
    "match a bad split."
)
_ACT_FEE_DRIFT = (
    "Fee settlement must be price-neutral. Investigate the settlement NAV "
    "snapshots, which are rebuilt forward; never edit the ledger to hide the drift."
)
_ACT_RISK = (
    "Risk runtime state is a derived cache. Recompute close_only/reason "
    "coherence from the authoritative risk decision; never leave an incoherent "
    "cached state standing."
)
_ACT_IDEMPOTENCY = (
    "A mutation began but never reached a terminal state. Consult the immutable "
    "ledger and audit trail to determine whether it committed, then reconcile "
    "forward; never infer completion from the idempotency record alone."
)
_ACT_AUDIT = (
    "The immutable audit trail must cover every admin state change. Investigate "
    "the un-audited override against the ledger; never backfill audit events to "
    "close the gap."
)
_ACT_LIVE = (
    "Live execution must stay disabled during recovery and restore-verify. "
    "Disable the live settings/overrides before proceeding; this is a "
    "configuration and state gate, not a ledger record."
)
_ACT_HWM = (
    "High-water marks derive from the authoritative NAV/share-price ledger and "
    "must never decrease on settlement. Rebuild the accrual's HWM forward from "
    "authoritative prices; never edit settled ledger rows."
)


# code -> severity (share/ledger/live discrepancies are critical or high;
# pure coherence checks are medium).
SEVERITY_CATALOG: dict[str, Severity] = {
    # --- new checks ---
    "LEDGER_UNBALANCED": Severity.critical,
    "NAV_RECOMPUTE_DIVERGES": Severity.high,
    "IDEMPOTENCY_PARTIAL": Severity.high,
    "AUDIT_MISSING_FOR_MUTATION": Severity.high,
    "LIVE_EXECUTION_ENABLED": Severity.critical,
    "HWM_INCONSISTENT": Severity.high,
    # --- reused WS2 diagnostics ---
    "CASH_LEDGER_MISMATCH": Severity.critical,
    "PAPER_BALANCE_LEDGER_MISMATCH": Severity.critical,
    "PAPER_BALANCE_NEGATIVE": Severity.critical,
    "POSITION_INVARIANT_VIOLATION": Severity.high,
    "ORDER_FILLED_QUANTITY_MISMATCH": Severity.high,
    "ORDER_FEES_MISMATCH": Severity.high,
    "SHARE_BALANCE_NEGATIVE": Severity.critical,
    "VAULT_TOTAL_SHARES_MISMATCH": Severity.critical,
    "NAV_COMPONENTS_MISMATCH": Severity.high,
    "FEE_SPLIT_MISMATCH": Severity.high,
    "FEE_SETTLEMENT_PRICE_DRIFT": Severity.medium,
    "RISK_STATE_INCOHERENT": Severity.medium,
}

# code -> scope. "global" for suite/config-wide state, "vault" for per-vault
# ledger/derivation checks, "accounting-period" for fee-period checks.
SCOPE_CATALOG: dict[str, str] = {
    "LEDGER_UNBALANCED": "vault",
    "NAV_RECOMPUTE_DIVERGES": "vault",
    "IDEMPOTENCY_PARTIAL": "global",
    "AUDIT_MISSING_FOR_MUTATION": "global",
    "LIVE_EXECUTION_ENABLED": "global",
    "HWM_INCONSISTENT": "accounting-period",
    "CASH_LEDGER_MISMATCH": "vault",
    "PAPER_BALANCE_LEDGER_MISMATCH": "global",
    "PAPER_BALANCE_NEGATIVE": "global",
    "POSITION_INVARIANT_VIOLATION": "vault",
    "ORDER_FILLED_QUANTITY_MISMATCH": "vault",
    "ORDER_FEES_MISMATCH": "vault",
    "SHARE_BALANCE_NEGATIVE": "vault",
    "VAULT_TOTAL_SHARES_MISMATCH": "vault",
    "NAV_COMPONENTS_MISMATCH": "vault",
    "FEE_SPLIT_MISMATCH": "accounting-period",
    "FEE_SETTLEMENT_PRICE_DRIFT": "accounting-period",
    "RISK_STATE_INCOHERENT": "vault",
}

_ACTION_CATALOG: dict[str, str] = {
    "LEDGER_UNBALANCED": _ACT_LEDGER_CASH,
    "NAV_RECOMPUTE_DIVERGES": _ACT_NAV,
    "IDEMPOTENCY_PARTIAL": _ACT_IDEMPOTENCY,
    "AUDIT_MISSING_FOR_MUTATION": _ACT_AUDIT,
    "LIVE_EXECUTION_ENABLED": _ACT_LIVE,
    "HWM_INCONSISTENT": _ACT_HWM,
    "CASH_LEDGER_MISMATCH": _ACT_LEDGER_CASH,
    "PAPER_BALANCE_LEDGER_MISMATCH": _ACT_PAPER_LEDGER,
    "PAPER_BALANCE_NEGATIVE": _ACT_PAPER_NEGATIVE,
    "POSITION_INVARIANT_VIOLATION": _ACT_POSITION,
    "ORDER_FILLED_QUANTITY_MISMATCH": _ACT_ORDER,
    "ORDER_FEES_MISMATCH": _ACT_ORDER,
    "SHARE_BALANCE_NEGATIVE": _ACT_SHARE_NEGATIVE,
    "VAULT_TOTAL_SHARES_MISMATCH": _ACT_VAULT_SHARES,
    "NAV_COMPONENTS_MISMATCH": _ACT_NAV,
    "FEE_SPLIT_MISMATCH": _ACT_FEE_SPLIT,
    "FEE_SETTLEMENT_PRICE_DRIFT": _ACT_FEE_DRIFT,
    "RISK_STATE_INCOHERENT": _ACT_RISK,
}

# Target ``kind`` for mismatches mapped out of the reused diagnostics (which
# only carry a ``vault_id``). New checks that know a finer-grained target set it
# explicitly rather than via this table.
_TARGET_KIND_CATALOG: dict[str, str] = {
    "CASH_LEDGER_MISMATCH": "vault",
    "PAPER_BALANCE_LEDGER_MISMATCH": "user",
    "PAPER_BALANCE_NEGATIVE": "user",
    "POSITION_INVARIANT_VIOLATION": "vault",
    "ORDER_FILLED_QUANTITY_MISMATCH": "vault",
    "ORDER_FEES_MISMATCH": "vault",
    "SHARE_BALANCE_NEGATIVE": "vault",
    "VAULT_TOTAL_SHARES_MISMATCH": "vault",
    "NAV_COMPONENTS_MISMATCH": "vault",
    "FEE_SPLIT_MISMATCH": "vault",
    "FEE_SETTLEMENT_PRICE_DRIFT": "vault",
    "RISK_STATE_INCOHERENT": "vault",
}

# The suite owns cash and NAV via the new LEDGER_UNBALANCED / NAV_RECOMPUTE_
# DIVERGES checks (which reuse the same pure helpers). To avoid double-reporting
# the same underlying discrepancy under two codes, the reused WS2 run below
# omits those two diagnostics; CASH_LEDGER_MISMATCH / NAV_COMPONENTS_MISMATCH
# remain in the catalogs as the WS2 aliases but are not separately emitted here.
_REUSED_CHECKS: tuple[DiagnosticCheck, ...] = tuple(
    check
    for check in ALL_CHECKS
    if check not in (DiagnosticCheck.CASH, DiagnosticCheck.NAV)
)

_NEW_CHECK_NAMES: tuple[str, ...] = (
    "LEDGER_UNBALANCED",
    "NAV_RECOMPUTE_DIVERGES",
    "IDEMPOTENCY_PARTIAL",
    "AUDIT_MISSING_FOR_MUTATION",
    "LIVE_EXECUTION_ENABLED",
    "HWM_INCONSISTENT",
)

# A mutation older than this that never completed is treated as a partial op.
_IDEMPOTENCY_PARTIAL_AGE = timedelta(minutes=5)


def _make(code: str, *, target: dict, expected: object = "", actual: object = "") -> Finding:
    """Build a Finding, drawing severity/scope/action from the catalogs."""
    return Finding(
        code=code,
        severity=SEVERITY_CATALOG[code],
        scope=SCOPE_CATALOG[code],
        target=target,
        expected="" if expected is None else str(expected),
        actual="" if actual is None else str(actual),
        recommended_action=_ACTION_CATALOG[code],
    )


def _expected_actual(mismatch: Mismatch) -> tuple[str, str]:
    """Best-effort extraction of expected/actual from a Mismatch's details.

    Diagnostics name the two sides variously (expected/actual, ledger/cached,
    recorded/derived); this normalizes them for the Finding without guessing at
    numbers that are not present.
    """
    details = mismatch.details
    expected = (
        details.get("expected")
        or details.get("recorded")
        or details.get("ledger")
        or details.get("nav")
        or ""
    )
    actual = (
        details.get("actual")
        or details.get("cached")
        or details.get("derived")
        or details.get("balance")
        or ""
    )
    if not expected and not actual:
        return ("invariant holds", mismatch.message)
    return (str(expected), str(actual))


def _finding_from_mismatch(mismatch: Mismatch) -> Finding:
    code = mismatch.code
    kind = _TARGET_KIND_CATALOG.get(code, "vault")
    expected, actual = _expected_actual(mismatch)
    return _make(
        code,
        target={"kind": kind, "id": mismatch.vault_id},
        expected=expected,
        actual=actual,
    )


# ---------------------------------------------------------------------------
# New read-only checks -- each returns list[Finding], never writes.
# ---------------------------------------------------------------------------


def _check_ledger_unbalanced(session: Session, vault: Vault) -> list[Finding]:
    """LEDGER_UNBALANCED (critical): the ledger entries balance by the
    accounting rules.

    REUSE: ``invariants._check_vault_cash`` re-derives cash purely from the
    immutable transaction + settlement ledger and only ever selects. It fully
    covers this assertion, so its discrepancy is surfaced here under
    LEDGER_UNBALANCED and *not* also under the WS2 alias CASH_LEDGER_MISMATCH
    (that diagnostic is omitted from the reused run to avoid double-reporting).
    """
    return [
        _make(
            "LEDGER_UNBALANCED",
            target={"kind": "vault", "id": vault.id},
            expected=finding.details.get("expected", ""),
            actual=finding.details.get("actual", ""),
        )
        for finding in _check_vault_cash(session, vault)
    ]


def _check_nav_recompute(session: Session, vault: Vault) -> list[Finding]:
    """NAV_RECOMPUTE_DIVERGES (high): re-add the latest complete snapshot's own
    authoritative components in memory and compare to its recorded NAV.

    REUSE: ``invariants._check_nav_components`` performs exactly this pure
    recompute-and-compare (it selects only the latest complete snapshot and
    never computes or writes a fresh one). Surfaced here under
    NAV_RECOMPUTE_DIVERGES; the WS2 alias NAV_COMPONENTS_MISMATCH is omitted
    from the reused run to avoid double-reporting the same discrepancy.
    """
    return [
        _make(
            "NAV_RECOMPUTE_DIVERGES",
            target={"kind": "vault", "id": vault.id},
            expected=finding.details.get("recorded", ""),
            actual=finding.details.get("derived", ""),
        )
        for finding in _check_nav_components(session, vault)
    ]


def _as_utc(value: datetime) -> datetime:
    """Treat a naive timestamp as UTC (SQLite round-trips drop tzinfo)."""
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value


def _check_idempotency_partial(session: Session, *, now: datetime) -> list[Finding]:
    """IDEMPOTENCY_PARTIAL (high): an idempotency record for an operation that
    began but never reached a terminal state.

    IMPORTANT (WS4 review fix): the completion writer
    (``idempotency.complete_idempotency``) sets ``resource_type``/``resource_id``
    *only at completion*, atomically with ``status="completed"`` and
    ``completed_at``. A genuinely interrupted operation is therefore always
    ``status="processing"`` with an EMPTY ``resource_type`` and no
    ``completed_at`` -- so gating on a non-empty ``resource_type`` would make
    this check unable to fire on any real partial record. The stale-``processing``
    state is itself the partial signal: a row still ``processing`` past the age
    threshold (and thus never completed) is reported for the operator to
    reconcile forward against the immutable ledger + audit trail. Read-only.
    """
    findings: list[Finding] = []
    rows = session.exec(
        select(IdempotencyRecord).where(
            IdempotencyRecord.status == "processing",
            IdempotencyRecord.completed_at.is_(None),
        )
    ).all()
    cutoff = now - _IDEMPOTENCY_PARTIAL_AGE
    for row in rows:
        created = _as_utc(row.created_at)
        if created >= cutoff:
            continue  # young enough to still be legitimately in flight
        expired = _as_utc(row.expires_at) <= now
        findings.append(
            _make(
                "IDEMPOTENCY_PARTIAL",
                target={"kind": "idempotency", "id": row.id},
                expected="a terminal idempotency status (completed/failed)",
                actual="processing (expired)" if expired else "processing (stale)",
            )
        )
    return findings


def _check_audit_for_mutations(session: Session) -> list[Finding]:
    """AUDIT_MISSING_FOR_MUTATION (high): every admin state change is covered by
    the immutable audit trail.

    Join: a ``FeatureFlagOverride`` is written together with a
    ``feature_flag.override`` / ``feature_flag.override.cleared`` audit event
    whose ``resource_type == "feature_flag_override"`` and whose
    ``resource_id`` is the override row's id (see ``feature_flags.py``). This
    check requires that exact per-row correspondence for every override, so it
    is non-vacuous: an override with no matching audit event is reported.
    ``resource_id`` is compared as a string because the audit column is textual
    while the override id is an int.
    """
    findings: list[Finding] = []
    overrides = session.exec(select(FeatureFlagOverride)).all()
    if not overrides:
        return findings
    audit_rows = session.exec(
        select(AuditEvent.resource_type, AuditEvent.resource_id).where(
            AuditEvent.resource_type == "feature_flag_override"
        )
    ).all()
    covered_ids = {str(resource_id) for _rtype, resource_id in audit_rows}
    for override in overrides:
        if str(override.id) not in covered_ids:
            findings.append(
                _make(
                    "AUDIT_MISSING_FOR_MUTATION",
                    target={"kind": "feature_flag_override", "id": override.id},
                    expected="a feature_flag_override audit event for this override",
                    actual="no matching audit event",
                )
            )
    return findings


def _check_live_execution(session: Session, settings: "Settings") -> list[Finding]:
    """LIVE_EXECUTION_ENABLED (critical): live execution is fully disabled.

    Every one of the three live settings must be False, and no feature-flag
    override may enable any flag whose name mentions "live". Any violation is a
    single critical, global finding.

    Scope note (WS4 review): the three ``settings`` flags reflect the PROCESS
    running the check, while the ``FeatureFlagOverride`` half is read from the
    inspected ``session`` (target-scoped). During restore-verify of a *foreign*
    target the setting half therefore describes the drill host, not the restored
    deployment; the DB-state (override) half is authoritative for the target.
    Callers may pass an explicit ``settings`` to ``run_integrity`` to assert a
    known-intended configuration.
    """
    findings: list[Finding] = []
    for attr in (
        "restricted_live_enabled",
        "public_live_enabled",
        "agent_live_trading_enabled",
    ):
        if getattr(settings, attr, False):
            findings.append(
                _make(
                    "LIVE_EXECUTION_ENABLED",
                    target={"kind": "setting", "id": attr},
                    expected="False",
                    actual="True",
                )
            )
    overrides = session.exec(
        select(FeatureFlagOverride).where(FeatureFlagOverride.enabled.is_(True))
    ).all()
    for override in overrides:
        if "live" in (override.flag_name or "").lower():
            findings.append(
                _make(
                    "LIVE_EXECUTION_ENABLED",
                    target={"kind": "feature_flag_override", "id": override.id},
                    expected="no enabled live feature-flag override",
                    actual=f"override enables {override.flag_name!r}",
                )
            )
    return findings


def _check_hwm_monotonic(session: Session, vault: Vault) -> list[Finding]:
    """HWM_INCONSISTENT (high): the high-water mark never decreases on
    settlement.

    Rule: for a settled, non-reversal ``FeeAccrual`` that recorded a
    ``new_high_water_mark``, the new mark must be >= the ``starting_high_water_
    mark``. The fee-split's internal consistency is covered elsewhere
    (FEE_SPLIT_MISMATCH); this check is only HWM monotonicity.
    """
    findings: list[Finding] = []
    accruals = session.exec(
        select(FeeAccrual).where(FeeAccrual.vault_id == vault.id)
    ).all()
    for accrual in accruals:
        if accrual.status != "settled" or accrual.reversal_of_id is not None:
            continue
        if accrual.new_high_water_mark is None:
            continue
        new_hwm = q(accrual.new_high_water_mark)
        starting = q(accrual.starting_high_water_mark)
        if new_hwm < starting:
            findings.append(
                _make(
                    "HWM_INCONSISTENT",
                    target={"kind": "fee_accrual", "id": accrual.id},
                    expected=f">= {starting}",
                    actual=str(new_hwm),
                )
            )
    return findings


# ---------------------------------------------------------------------------
# Report + entry point
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class IntegrityReport:
    findings: list[Finding]
    counts_by_severity: dict[str, int]
    checks_run: list[str]
    duration_ms: float
    ok: bool


def _counts_by_severity(findings: list[Finding]) -> dict[str, int]:
    counts = {severity.value: 0 for severity in Severity}
    for finding in findings:
        counts[Severity(finding.severity).value] += 1
    return counts


def _is_ok(findings: list[Finding]) -> bool:
    return not any(
        _SEVERITY_RANK[Severity(finding.severity)] >= _OK_BLOCKING_RANK
        for finding in findings
    )


def run_integrity(
    session: Session,
    *,
    settings: "Settings | None" = None,
    now: datetime | None = None,
) -> IntegrityReport:
    """Run the full read-only recovery integrity suite against ``session``.

    Reads only -- never writes. ``settings`` defaults to the process settings
    (the live-execution gate reads it); a caller may pass an explicit settings
    object to verify a restored deployment's intended configuration. ``now``
    defaults to the current UTC time (used only for the idempotency-age
    threshold) and may be pinned for deterministic checks.
    """
    started = time.perf_counter()
    if settings is None:
        from ...config import settings as settings  # noqa: PLW0127
    if now is None:
        now = datetime.now(timezone.utc)

    findings: list[Finding] = []
    vaults = all_vaults(session)

    # Reused WS2 diagnostics (global scope also runs the user-scoped paper
    # balance checks once, then every per-vault check for every vault). Cash and
    # NAV are intentionally excluded -- the new checks below own them.
    diagnostics = run_diagnostics(
        session,
        scope="global",
        vaults=vaults,
        checks=[check.value for check in _REUSED_CHECKS],
    )
    findings.extend(_finding_from_mismatch(m) for m in diagnostics.mismatches)

    # New per-vault checks.
    for vault in vaults:
        findings.extend(_check_ledger_unbalanced(session, vault))
        findings.extend(_check_nav_recompute(session, vault))
        findings.extend(_check_hwm_monotonic(session, vault))

    # New global checks.
    findings.extend(_check_idempotency_partial(session, now=now))
    findings.extend(_check_audit_for_mutations(session))
    findings.extend(_check_live_execution(session, settings))

    duration_ms = (time.perf_counter() - started) * 1000
    checks_run = [check.value for check in _REUSED_CHECKS] + list(_NEW_CHECK_NAMES)
    return IntegrityReport(
        findings=findings,
        counts_by_severity=_counts_by_severity(findings),
        checks_run=checks_run,
        duration_ms=duration_ms,
        ok=_is_ok(findings),
    )
