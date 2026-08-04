"""Immutable server-attested runtime readiness evidence."""
from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal
from typing import Any, Literal

from sqlalchemy import update
from sqlmodel import Session, select

from ..config import settings
from ..models import AgentDeployment, StrategyAgent
from .errors import ErrorCode, V1Error
from .idempotency import (
    claim_idempotency,
    complete_idempotency,
    preclassify_idempotency,
)
from .models import (
    AgentApiKey,
    AgentVersion,
    ReadinessResult,
    ReadinessRun,
    RuntimeEvent,
    Vault,
    VaultRiskLimits,
    utcnow,
)
from .redaction import redact_bounded_details
from .runtime_auth import RuntimePrincipal
from .runtime_telemetry import cleanup_readiness_intents
from .schemas import ReadinessResultOut, ReadinessRunOut


REQUIRED_READINESS_TESTS = (
    "authentication",
    "heartbeat",
    "context",
    "market_data",
    "risk_limits",
    "decision_write",
    "log_write",
    "intent_schema",
    "invalid_market",
    "duplicate_idempotency",
)


@dataclass(frozen=True)
class ReadinessValidity:
    state: Literal["CURRENT", "STALE"]
    reasons: tuple[str, ...]


def _decimal(value: Decimal) -> str:
    return format(value, "f")


def _risk_material(limits: VaultRiskLimits) -> dict[str, Any]:
    return {
        "max_leverage": _decimal(limits.max_leverage),
        "max_position_notional": _decimal(limits.max_position_notional),
        "max_position_pct_nav": _decimal(limits.max_position_pct_nav),
        "max_total_exposure_pct_nav": _decimal(limits.max_total_exposure_pct_nav),
        "max_market_exposure_pct_nav": _decimal(limits.max_market_exposure_pct_nav),
        "max_daily_loss_pct": _decimal(limits.max_daily_loss_pct),
        "max_drawdown_pct": _decimal(limits.max_drawdown_pct),
        "max_order_notional": _decimal(limits.max_order_notional),
        "max_orders_per_minute": limits.max_orders_per_minute,
        "max_slippage_bps": limits.max_slippage_bps,
        "minimum_liquidity": _decimal(limits.minimum_liquidity),
        "allowed_markets": sorted(set(limits.allowed_markets)),
        "allowed_order_types": sorted(set(limits.allowed_order_types)),
        "cooldown_seconds": limits.cooldown_seconds,
        "close_only": limits.close_only,
    }


def _policy_material() -> dict[str, str]:
    return {
        "protocol_supported": settings.runtime_protocol_supported,
        "protocol_deprecated": settings.runtime_protocol_deprecated,
        "sdk_supported": settings.runtime_sdk_supported,
        "readiness_market": settings.readiness_market.strip().upper(),
        "readiness_notional": str(settings.readiness_notional),
    }


def _fingerprint_value(
    deployment: AgentDeployment,
    version: AgentVersion,
    key: AgentApiKey,
    limits: VaultRiskLimits,
    protocol_policy_version: str,
    sdk_policy_version: str,
) -> dict[str, Any]:
    policy = _policy_material()
    policy["protocol_supported"] = protocol_policy_version
    policy["sdk_supported"] = sdk_policy_version
    return {
        "deployment": {
            "id": deployment.id,
            "agent_id": deployment.agent_id,
            "agent_version_id": deployment.agent_version_id,
            "spec_hash": deployment.spec_hash,
            "mode": deployment.mode,
            "environment": deployment.environment,
        },
        "version": {
            "id": version.id,
            "agent_id": version.agent_id,
            "runtime_protocol_version": version.runtime_protocol_version,
            "source_commit": version.source_commit,
            "activated_at": version.activated_at.isoformat() if version.activated_at else "",
            "retired_at": version.retired_at.isoformat() if version.retired_at else "",
        },
        "credential": {
            "id": key.id,
            "agent_id": key.agent_id,
            "deployment_id": key.deployment_id,
            "environment": key.environment,
            "scopes": sorted(set(key.scopes)),
            "replacement_key_id": key.replacement_key_id,
            "replaced_key_id": key.replaced_key_id,
            "revoked_at": key.revoked_at.isoformat() if key.revoked_at else "",
            "expires_at": key.expires_at.isoformat() if key.expires_at else "",
        },
        "risk": _risk_material(limits),
        "policy": policy,
    }


def readiness_fingerprint(
    deployment: AgentDeployment,
    version: AgentVersion,
    key: AgentApiKey,
    limits: VaultRiskLimits,
    protocol_policy_version: str,
    sdk_policy_version: str,
) -> str:
    encoded = json.dumps(
        _fingerprint_value(
            deployment,
            version,
            key,
            limits,
            protocol_policy_version,
            sdk_policy_version,
        ),
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=True,
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def _load_authority(
    session: Session, run: ReadinessRun
) -> tuple[StrategyAgent, AgentDeployment, AgentVersion, AgentApiKey, VaultRiskLimits]:
    agent = session.get(StrategyAgent, run.agent_id)
    deployment = session.get(AgentDeployment, run.deployment_id)
    version = session.get(AgentVersion, run.agent_version_id)
    key = session.get(AgentApiKey, run.credential_id)
    limits = session.exec(
        select(VaultRiskLimits)
        .join(Vault, VaultRiskLimits.vault_id == Vault.id)
        .where(Vault.agent_id == run.agent_id)
    ).one_or_none()
    if None in (agent, deployment, version, key, limits):
        raise V1Error(
            409,
            ErrorCode.READINESS_RESTRICTED,
            "Readiness authority is unavailable",
        )
    return agent, deployment, version, key, limits  # type: ignore[return-value]


def _require_run(
    session: Session,
    principal: RuntimePrincipal,
    run_id: int,
    *,
    running: bool = True,
) -> ReadinessRun:
    run = session.get(ReadinessRun, run_id)
    matches = (
        run is not None
        and run.agent_id == principal.agent_id
        and run.deployment_id == principal.deployment_id
        and run.agent_version_id == principal.agent_version_id
        and run.credential_id == principal.credential_id
        and run.protocol_version == principal.protocol_version
        and run.sdk_version == principal.sdk_version
        and run.runtime_version == principal.runtime_version
    )
    if not matches or (running and run.status != "running"):
        raise V1Error(
            409,
            ErrorCode.READINESS_RESTRICTED,
            "Readiness run is unavailable for this runtime",
        )
    return run


def _running_run_claim_statement(
    principal: RuntimePrincipal,
    run_id: int,
):
    """Build the portable write used to serialize one still-running run."""
    return (
        update(ReadinessRun)
        .where(
            ReadinessRun.id == run_id,
            ReadinessRun.status == "running",
            ReadinessRun.agent_id == principal.agent_id,
            ReadinessRun.deployment_id == principal.deployment_id,
            ReadinessRun.agent_version_id == principal.agent_version_id,
            ReadinessRun.credential_id == principal.credential_id,
            ReadinessRun.protocol_version == principal.protocol_version,
            ReadinessRun.sdk_version == principal.sdk_version,
            ReadinessRun.runtime_version == principal.runtime_version,
        )
        .values(status=ReadinessRun.status)
        .returning(ReadinessRun.id)
        .execution_options(synchronize_session=False)
    )


def _claim_running_run(
    session: Session,
    principal: RuntimePrincipal,
    run_id: int,
) -> ReadinessRun:
    """Lock/claim a running run until this transaction commits or rolls back.

    PostgreSQL takes a row-level write lock. SQLite takes its writer boundary,
    which provides the equivalent transaction ordering for the file-backed
    single database.
    """
    winner = session.exec(
        _running_run_claim_statement(principal, run_id)
    ).first()
    if winner is None:
        raise V1Error(
            409,
            ErrorCode.READINESS_RESTRICTED,
            "Readiness run is unavailable for this runtime",
        )
    session.expire_all()
    run = session.get(ReadinessRun, run_id)
    if run is None:  # Defensive: the guarded UPDATE returned this primary key.
        raise V1Error(
            409,
            ErrorCode.READINESS_RESTRICTED,
            "Readiness run is unavailable for this runtime",
        )
    return run


def validate_readiness_run(
    session: Session,
    principal: RuntimePrincipal,
    readiness_run_id: int | None,
) -> ReadinessRun | None:
    """Validate an optional run before the real endpoint performs any work."""
    if readiness_run_id is None:
        return None
    return _require_run(session, principal, readiness_run_id)


def attest_readiness_result(
    session: Session,
    principal: RuntimePrincipal,
    readiness_run_id: int | None,
    test_name: str,
    *,
    request_id: str,
    referenced_resource_type: str,
    referenced_resource_id: str,
    status: Literal["passed", "failed"] = "passed",
    failure_code: str = "",
    diagnostic_details: dict[str, Any] | None = None,
) -> ReadinessResult | None:
    """Persist the first server observation for one required test, immutably."""
    if readiness_run_id is None:
        return None
    if test_name not in REQUIRED_READINESS_TESTS:
        raise ValueError(f"unsupported readiness test: {test_name}")
    run = _claim_running_run(session, principal, readiness_run_id)
    existing = session.exec(
        select(ReadinessResult).where(
            ReadinessResult.readiness_run_id == run.id,
            ReadinessResult.test_name == test_name,
        )
    ).one_or_none()
    if existing is not None:
        return existing
    now = utcnow()
    result = ReadinessResult(
        readiness_run_id=run.id,
        test_name=test_name,
        status=status,
        deployment_id=principal.deployment_id,
        agent_version_id=principal.agent_version_id,
        credential_id=principal.credential_id,
        protocol_version=principal.protocol_version,
        sdk_version=principal.sdk_version,
        runtime_version=principal.runtime_version,
        request_id=request_id[:128],
        referenced_resource_type=referenced_resource_type[:80],
        referenced_resource_id=referenced_resource_id[:160],
        failure_code=failure_code[:80],
        diagnostic_details=redact_bounded_details(diagnostic_details),
        started_at=now,
        completed_at=now,
    )
    session.add(result)
    session.flush()
    return result


def start_readiness_run(
    session: Session,
    principal: RuntimePrincipal,
    key: str,
    *,
    request_id: str,
) -> ReadinessRun:
    payload: dict[str, Any] = {}
    preclassify_idempotency(
        session,
        "runtime",
        str(principal.credential_id),
        "runtime.readiness-runs.start",
        key,
        payload,
    )
    if principal.environment != "restricted_live":
        raise V1Error(
            409,
            ErrorCode.READINESS_RESTRICTED,
            "Automated readiness is available only in the restricted_live environment",
        )
    probe = ReadinessRun(
        agent_id=principal.agent_id,
        deployment_id=principal.deployment_id,
        agent_version_id=principal.agent_version_id,
        credential_id=principal.credential_id,
        protocol_version=principal.protocol_version,
        sdk_version=principal.sdk_version,
        runtime_version=principal.runtime_version,
        validity_fingerprint="",
    )
    _, deployment, version, credential, limits = _load_authority(session, probe)
    if (
        deployment.mode != "restricted_live"
        or deployment.environment != "restricted_live"
        or credential.environment != "restricted_live"
    ):
        raise V1Error(
            409,
            ErrorCode.READINESS_RESTRICTED,
            "Automated readiness is available only in the restricted_live environment",
        )
    claim = claim_idempotency(
        session,
        "runtime",
        str(principal.credential_id),
        "runtime.readiness-runs.start",
        key,
        payload,
    )
    run = ReadinessRun(
        agent_id=principal.agent_id,
        deployment_id=principal.deployment_id,
        agent_version_id=principal.agent_version_id,
        credential_id=principal.credential_id,
        protocol_version=principal.protocol_version,
        sdk_version=principal.sdk_version,
        runtime_version=principal.runtime_version,
        validity_fingerprint=readiness_fingerprint(
            deployment,
            version,
            credential,
            limits,
            settings.runtime_protocol_supported,
            settings.runtime_sdk_supported,
        ),
    )
    session.add(run)
    session.flush()
    attest_readiness_result(
        session,
        principal,
        run.id,
        "authentication",
        request_id=request_id,
        referenced_resource_type="credential",
        referenced_resource_id=str(principal.credential_id),
    )
    session.add(
        RuntimeEvent(
            agent_id=principal.agent_id,
            deployment_id=principal.deployment_id,
            event_type="readiness.started",
            credential_id=principal.credential_id,
            request_id=request_id,
            readiness_run_id=run.id,
            message="Runtime readiness run started",
            payload={"run_id": run.id},
        )
    )
    complete_idempotency(
        session,
        claim,
        201,
        "readiness_run",
        str(run.id),
        {"historical_status": "running"},
    )
    session.commit()
    session.refresh(run)
    return run


def finalize_readiness_run(
    session: Session,
    principal: RuntimePrincipal,
    run_id: int,
    key: str,
    *,
    request_id: str,
) -> ReadinessRun:
    payload = {"readiness_run_id": run_id}
    preclassify_idempotency(
        session,
        "runtime",
        str(principal.credential_id),
        "runtime.readiness-runs.finalize",
        key,
        payload,
    )
    claim = claim_idempotency(
        session,
        "runtime",
        str(principal.credential_id),
        "runtime.readiness-runs.finalize",
        key,
        payload,
    )
    run = _claim_running_run(session, principal, run_id)
    results = session.exec(
        select(ReadinessResult).where(ReadinessResult.readiness_run_id == run.id)
    ).all()
    by_name = {result.test_name: result for result in results}
    run.status = (
        "passed"
        if all(
            name in by_name and by_name[name].status == "passed"
            for name in REQUIRED_READINESS_TESTS
        )
        else "failed"
    )
    run.completed_at = utcnow()
    cleanup_readiness_intents(session, run.id, principal=principal)
    session.add(run)
    session.add(
        RuntimeEvent(
            agent_id=principal.agent_id,
            deployment_id=principal.deployment_id,
            event_type="readiness.finalized",
            credential_id=principal.credential_id,
            request_id=request_id,
            readiness_run_id=run.id,
            message=f"Runtime readiness run {run.status}",
            payload={"run_id": run.id, "historical_status": run.status},
        )
    )
    complete_idempotency(
        session,
        claim,
        200,
        "readiness_run",
        str(run.id),
        {"historical_status": run.status},
    )
    session.commit()
    session.refresh(run)
    return run


def readiness_validity(session: Session, run: ReadinessRun) -> ReadinessValidity:
    reasons: list[str] = []
    if run.status != "passed":
        reasons.append("historical_status_not_passed")
    try:
        agent, deployment, version, credential, limits = _load_authority(session, run)
    except V1Error:
        return ReadinessValidity("STALE", ("authority_unavailable",))
    now = datetime.now(timezone.utc)
    if agent.current_version_id != run.agent_version_id:
        reasons.append("agent_version_changed")
    if credential.replacement_key_id is not None or credential.revoked_at is not None:
        reasons.append("credential_replaced_or_revoked")
    expires_at = credential.expires_at
    if expires_at is not None:
        aware_expires = (
            expires_at.replace(tzinfo=timezone.utc)
            if expires_at.tzinfo is None
            else expires_at.astimezone(timezone.utc)
        )
        if aware_expires <= now:
            reasons.append("credential_expired")
    replacement = session.exec(
        select(AgentApiKey.id).where(AgentApiKey.replaced_key_id == run.credential_id)
    ).first()
    if replacement is not None:
        reasons.append("credential_replaced")
    newer_deployment = session.exec(
        select(AgentDeployment.id)
        .where(
            AgentDeployment.agent_id == run.agent_id,
            AgentDeployment.id != run.deployment_id,
            AgentDeployment.created_at >= run.started_at,
            AgentDeployment.status.not_in(["stopped", "killed", "failed"]),
        )
        .order_by(AgentDeployment.created_at.desc(), AgentDeployment.id.desc())
    ).first()
    if newer_deployment is not None:
        reasons.append("deployment_replaced")
    if run.protocol_version != settings.runtime_protocol_supported:
        reasons.append("protocol_policy_changed")
    if run.sdk_version != settings.runtime_sdk_supported:
        reasons.append("sdk_policy_changed")
    current = readiness_fingerprint(
        deployment,
        version,
        credential,
        limits,
        settings.runtime_protocol_supported,
        settings.runtime_sdk_supported,
    )
    if current != run.validity_fingerprint:
        reasons.append("configuration_changed")
    unique_reasons = tuple(dict.fromkeys(reasons))
    return ReadinessValidity(
        "CURRENT" if not unique_reasons else "STALE", unique_reasons
    )


def readiness_run_out(session: Session, run: ReadinessRun) -> ReadinessRunOut:
    validity = readiness_validity(session, run)
    results = session.exec(
        select(ReadinessResult)
        .where(ReadinessResult.readiness_run_id == run.id)
        .order_by(ReadinessResult.id)
    ).all()
    return ReadinessRunOut(
        id=run.id,
        historical_status=run.status,
        current_validity=validity.state,
        validity_reasons=list(validity.reasons),
        results=[ReadinessResultOut.model_validate(result) for result in results],
        started_at=run.started_at,
        completed_at=run.completed_at,
    )
