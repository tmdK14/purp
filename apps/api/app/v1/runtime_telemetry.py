"""Bounded runtime telemetry and structural, execution-disabled trade intents."""
from __future__ import annotations

import hashlib
import hmac
import json
from datetime import datetime, timezone
from decimal import Decimal
from typing import Any, cast

from sqlalchemy.exc import IntegrityError
from sqlmodel import Session, select

from ..config import settings
from ..models import AgentDeployment
from .errors import ErrorCode, V1Error
from .idempotency import (
    canonical_request_hash,
    claim_idempotency,
    complete_idempotency,
    is_expected_unique_violation,
    preclassify_idempotency,
)
from .models import (
    AgentApiKey,
    ReadinessRun,
    RuntimeEvent,
    TradeIntent,
    V1AgentDecision,
    Vault,
)
from .redaction import redact_secrets
from .runtime_auth import RuntimePrincipal
from .runtime_market_data import read_runtime_market_data
from .schemas import (
    DecisionAcceptedOut,
    DecisionRequest,
    LogBatchAcceptedOut,
    LogBatchRequest,
    RuntimeMarketDataQuery,
    TradeIntentAcceptedOut,
    TradeIntentRequest,
)


_LOG_SEVERITY = {"debug": 0, "info": 1, "warning": 2, "error": 3}


def _serialized_size(request: Any) -> int:
    try:
        payload = request.model_dump(mode="json")
        return len(
            json.dumps(
                payload,
                sort_keys=True,
                separators=(",", ":"),
                ensure_ascii=True,
            ).encode("utf-8")
        )
    except (RecursionError, TypeError, ValueError) as error:
        raise V1Error(
            422,
            ErrorCode.VALIDATION_ERROR,
            "Runtime payload is not valid bounded JSON",
        ) from error


def _require_payload_size(request: Any, maximum: int, payload_type: str) -> None:
    size = _serialized_size(request)
    if size > maximum:
        raise V1Error(
            413,
            ErrorCode.PAYLOAD_TOO_LARGE,
            f"Runtime {payload_type} payload exceeds the configured limit",
            {"maximum_bytes": maximum},
        )


def _validate_readiness_run(
    session: Session,
    principal: RuntimePrincipal,
    readiness_run_id: int,
) -> ReadinessRun:
    run = session.get(ReadinessRun, readiness_run_id)
    if (
        run is None
        or run.status != "running"
        or run.agent_id != principal.agent_id
        or run.agent_version_id != principal.agent_version_id
        or run.deployment_id != principal.deployment_id
        or run.credential_id != principal.credential_id
        or run.protocol_version != principal.protocol_version
        or run.sdk_version != principal.sdk_version
        or run.runtime_version != principal.runtime_version
    ):
        raise V1Error(
            409,
            ErrorCode.READINESS_RESTRICTED,
            "Readiness run is unavailable for this runtime",
        )
    return run


def _validate_intent_link(
    session: Session,
    principal: RuntimePrincipal,
    trade_intent_id: int | None,
) -> TradeIntent | None:
    if trade_intent_id is None:
        return None
    intent = session.get(TradeIntent, trade_intent_id)
    if (
        intent is None
        or intent.agent_id != principal.agent_id
        or intent.agent_version_id != principal.agent_version_id
        or intent.deployment_id != principal.deployment_id
    ):
        raise V1Error(
            422,
            ErrorCode.VALIDATION_ERROR,
            "Decision trade-intent linkage is invalid",
            {"field": "trade_intent_id"},
        )
    return intent


def write_decision(
    session: Session,
    principal: RuntimePrincipal,
    request: DecisionRequest,
    key: str,
    *,
    commit: bool = True,
) -> DecisionAcceptedOut:
    payload = request.model_dump(mode="json")
    preclassify_idempotency(
        session,
        "runtime",
        str(principal.credential_id),
        "runtime.decisions",
        key,
        payload,
    )
    _require_payload_size(
        request, settings.runtime_decision_max_bytes, "decision"
    )
    linked_intent = _validate_intent_link(
        session, principal, request.trade_intent_id
    )
    claim = claim_idempotency(
        session,
        "runtime",
        str(principal.credential_id),
        "runtime.decisions",
        key,
        payload,
    )
    evidence = cast(list[dict[str, Any]], redact_secrets(request.evidence))
    decision = V1AgentDecision(
        agent_id=principal.agent_id,
        agent_version_id=principal.agent_version_id,
        deployment_id=principal.deployment_id,
        trade_intent_id=linked_intent.id if linked_intent is not None else None,
        decision_type=cast(str, redact_secrets(request.decision_type)),
        summary=cast(str, redact_secrets(request.summary)),
        reasoning=cast(str, redact_secrets(request.reasoning)),
        evidence=evidence,
        confidence=request.confidence,
    )
    session.add(decision)
    session.flush()
    complete_idempotency(
        session,
        claim,
        201,
        "decision",
        str(decision.id),
        {"status": "recorded", "untrusted_claim": True},
    )
    if commit:
        session.commit()
    else:
        session.flush()
    return DecisionAcceptedOut(id=decision.id)


def _log_replay(existing: RuntimeEvent) -> V1Error:
    return V1Error(
        409,
        ErrorCode.IDEMPOTENCY_REPLAY,
        "Log batch was already recorded",
        {
            "response_status": 201,
            "resource_type": "log_batch",
            "resource_id": str(existing.id),
        },
    )


def _log_conflict(existing: RuntimeEvent) -> V1Error:
    return V1Error(
        409,
        ErrorCode.IDEMPOTENCY_CONFLICT,
        "Log batch identifier was used with another payload",
        {
            "resource_type": "log_batch",
            "resource_id": str(existing.id),
        },
    )


def _log_request_payload(request: LogBatchRequest) -> dict[str, Any]:
    return {
        "batch_id": request.batch_id,
        "logs": redact_secrets(
            [entry.model_dump(mode="json") for entry in request.logs]
        ),
        "readiness_run_id": request.readiness_run_id,
    }


def _log_request_hash(
    session: Session,
    principal: RuntimePrincipal,
    request: LogBatchRequest,
) -> str:
    credential = session.get(AgentApiKey, principal.credential_id)
    if credential is None:
        raise V1Error(
            401,
            ErrorCode.INVALID_CREDENTIAL,
            "Runtime credential is unavailable",
        )
    canonical_hash = canonical_request_hash(request.model_dump(mode="json"))
    digest = hmac.new(
        credential.key_hash.encode("utf-8"),
        canonical_hash.encode("ascii"),
        hashlib.sha256,
    ).hexdigest()
    return f"hmac-sha256:{digest}"


def _stored_safe_log_payload(existing: RuntimeEvent) -> dict[str, Any]:
    return {
        "batch_id": existing.payload.get("batch_id"),
        "logs": existing.payload.get("logs"),
        "readiness_run_id": existing.readiness_run_id,
    }


def _classify_log_batch(
    existing: RuntimeEvent,
    request_hash: str,
    normalized_payload: dict[str, Any],
    safe_payload: dict[str, Any],
) -> None:
    stored_request_hash = existing.payload.get("_request_hash")
    if isinstance(stored_request_hash, str):
        if stored_request_hash != request_hash:
            raise _log_conflict(existing)
        raise _log_replay(existing)

    # A legacy event has no keyed fingerprint of the normalized raw request.
    # Redaction can map distinct secrets to the same safe payload, so replay is
    # knowable only when the incoming normalized request did not change during
    # redaction and exactly matches the stored safe representation.
    if (
        normalized_payload != safe_payload
        or safe_payload != _stored_safe_log_payload(existing)
    ):
        raise _log_conflict(existing)
    raise _log_replay(existing)


def _load_log_batch(
    session: Session, credential_id: int, batch_id: str
) -> RuntimeEvent | None:
    return session.exec(
        select(RuntimeEvent).where(
            RuntimeEvent.credential_id == credential_id,
            RuntimeEvent.log_batch_id == batch_id,
        )
    ).one_or_none()


def write_log_batch(
    session: Session,
    principal: RuntimePrincipal,
    request: LogBatchRequest,
    *,
    request_id: str,
    commit: bool = True,
) -> LogBatchAcceptedOut:
    normalized_payload = request.model_dump(mode="json")
    safe_payload = _log_request_payload(request)
    request_hash = _log_request_hash(session, principal, request)
    existing = _load_log_batch(session, principal.credential_id, request.batch_id)
    if existing is not None:
        _classify_log_batch(
            existing, request_hash, normalized_payload, safe_payload
        )
    if len(request.logs) > settings.runtime_log_batch_max_items:
        raise V1Error(
            413,
            ErrorCode.PAYLOAD_TOO_LARGE,
            "Runtime log batch contains too many entries",
            {"maximum_items": settings.runtime_log_batch_max_items},
        )
    _require_payload_size(
        request, settings.runtime_log_batch_max_bytes, "log batch"
    )
    if request.readiness_run_id is not None:
        _validate_readiness_run(session, principal, request.readiness_run_id)

    logs = cast(list[dict[str, Any]], safe_payload["logs"])
    severity = max(
        (entry.level for entry in request.logs),
        key=lambda level: _LOG_SEVERITY[level],
    )
    event = RuntimeEvent(
        agent_id=principal.agent_id,
        deployment_id=principal.deployment_id,
        event_type="runtime.logs",
        credential_id=principal.credential_id,
        request_id=request_id,
        readiness_run_id=request.readiness_run_id,
        log_batch_id=request.batch_id,
        severity=severity,
        message=f"Runtime log batch ({len(logs)} entries)",
        payload={
            "batch_id": request.batch_id,
            "logs": logs,
            "_request_hash": request_hash,
        },
    )
    try:
        session.add(event)
        if commit:
            session.commit()
        else:
            session.flush()
    except IntegrityError as error:
        session.rollback()
        if not is_expected_unique_violation(
            error,
            constraint="uq_runtime_event_log_batch",
            sqlite_columns=(
                "runtime_events.credential_id",
                "runtime_events.log_batch_id",
            ),
        ):
            raise
        existing = _load_log_batch(
            session, principal.credential_id, request.batch_id
        )
        if existing is not None:
            _classify_log_batch(
                existing, request_hash, normalized_payload, safe_payload
            )
        raise
    return LogBatchAcceptedOut(id=event.id, log_count=len(logs))


def _restricted_live_vault(
    session: Session, principal: RuntimePrincipal
) -> Vault:
    projection = session.exec(
        select(AgentDeployment, Vault)
        .join(Vault, Vault.agent_id == AgentDeployment.agent_id)
        .where(
            AgentDeployment.id == principal.deployment_id,
            AgentDeployment.agent_id == principal.agent_id,
            AgentDeployment.agent_version_id == principal.agent_version_id,
        )
    ).one_or_none()
    if projection is None:
        raise V1Error(
            409,
            ErrorCode.DEPLOYMENT_UNAVAILABLE,
            "Runtime vault is unavailable",
        )
    deployment, vault = projection
    # Live-testnet is the only accepted vocabulary. An archived legacy row or
    # any non-``restricted_live`` mode fails closed here; execution itself is
    # separately gated by venue readiness (see execution/interface.py).
    if (
        vault.archived
        or principal.environment != "restricted_live"
        or deployment.environment != "restricted_live"
        or deployment.mode != "restricted_live"
        or vault.mode != "restricted_live"
    ):
        raise V1Error(
            409,
            ErrorCode.ENVIRONMENT_DENIED,
            "Structural trade intents require the restricted_live environment",
            {"required_environment": "restricted_live"},
        )
    return vault


def _validate_readiness_intent(
    session: Session,
    principal: RuntimePrincipal,
    request: TradeIntentRequest,
) -> None:
    if request.readiness_run_id is None:
        return
    _validate_readiness_run(session, principal, request.readiness_run_id)
    if request.market != settings.readiness_market.strip().upper():
        raise V1Error(
            409,
            ErrorCode.READINESS_RESTRICTED,
            "Readiness intent market is not the approved test market",
            {"approved_market": settings.readiness_market.strip().upper()},
        )
    maximum = Decimal(str(settings.readiness_notional))
    if (
        request.notional_usd is None
        or request.notional_usd > maximum
        or request.quantity is not None
    ):
        raise V1Error(
            409,
            ErrorCode.READINESS_RESTRICTED,
            "Readiness intent size is outside the approved test bound",
            {"maximum_notional": format(maximum, "f")},
        )


def _client_intent_conflict(
    session: Session, principal: RuntimePrincipal, client_intent_id: str
) -> TradeIntent | None:
    return session.exec(
        select(TradeIntent).where(
            TradeIntent.deployment_id == principal.deployment_id,
            TradeIntent.client_intent_id == client_intent_id,
        )
    ).one_or_none()


def _deployment_key_conflict(
    session: Session, principal: RuntimePrincipal, key: str
) -> TradeIntent | None:
    return session.exec(
        select(TradeIntent).where(
            TradeIntent.deployment_id == principal.deployment_id,
            TradeIntent.idempotency_key == key,
        )
    ).one_or_none()


def submit_structural_intent(
    session: Session,
    principal: RuntimePrincipal,
    request: TradeIntentRequest,
    key: str,
    *,
    commit: bool = True,
) -> TradeIntentAcceptedOut:
    payload = request.model_dump(mode="json")
    preclassify_idempotency(
        session,
        "runtime",
        str(principal.credential_id),
        "runtime.trade-intents",
        key,
        payload,
    )
    existing_client_intent = _client_intent_conflict(
        session, principal, request.client_intent_id
    )
    if existing_client_intent is not None:
        raise V1Error(
            409,
            ErrorCode.IDEMPOTENCY_CONFLICT,
            "Client intent identifier was already used",
            {
                "resource_type": "trade_intent",
                "resource_id": str(existing_client_intent.id),
            },
        )
    existing_deployment_key = _deployment_key_conflict(session, principal, key)
    if existing_deployment_key is not None:
        raise V1Error(
            409,
            ErrorCode.IDEMPOTENCY_CONFLICT,
            "Idempotency key was already used for this deployment",
            {
                "resource_type": "trade_intent",
                "resource_id": str(existing_deployment_key.id),
            },
        )

    _require_payload_size(
        request, settings.runtime_decision_max_bytes, "trade intent"
    )
    if request.readiness_run_id is not None and principal.environment != "restricted_live":
        raise V1Error(
            409,
            ErrorCode.READINESS_RESTRICTED,
            "Automated readiness intents are available only in the restricted_live environment",
        )
    vault = _restricted_live_vault(session, principal)
    _validate_readiness_intent(session, principal, request)
    read_runtime_market_data(
        session,
        principal,
        RuntimeMarketDataQuery(markets=request.market, timeframe="1m", limit=1),
    )
    # Semantic validation precedes the durable claim. This is required on
    # SQLite too: releasing the first savepoint in an otherwise empty
    # transaction can make a rejected processing claim durable.
    claim = claim_idempotency(
        session,
        "runtime",
        str(principal.credential_id),
        "runtime.trade-intents",
        key,
        payload,
    )

    metadata = cast(dict[str, Any], redact_secrets(request.metadata))
    metadata.update(
        {
            "phase": "readiness" if request.readiness_run_id else "runtime",
            "execution_enabled": False,
        }
    )
    intent = TradeIntent(
        agent_id=principal.agent_id,
        agent_version_id=principal.agent_version_id,
        deployment_id=principal.deployment_id,
        vault_id=vault.id,
        client_intent_id=request.client_intent_id,
        idempotency_key=key,
        market=request.market,
        action=request.action,
        side=request.side,
        intent_type="trade",
        order_type=request.order_type,
        requested_notional=request.notional_usd,
        requested_quantity=request.quantity,
        limit_price=request.limit_price,
        stop_price=None,
        time_in_force=request.time_in_force,
        reduce_only=request.reduce_only,
        reason=cast(str, redact_secrets(request.reason)),
        confidence=request.confidence,
        metadata_=metadata,
        status="received",
        readiness_run_id=request.readiness_run_id,
        is_readiness_test=request.readiness_run_id is not None,
    )
    try:
        session.add(intent)
        session.flush()
    except IntegrityError as error:
        session.rollback()
        is_client_conflict = is_expected_unique_violation(
            error,
            constraint="uq_trade_intent_client",
            sqlite_columns=(
                "trade_intents.deployment_id",
                "trade_intents.client_intent_id",
            ),
        )
        is_key_conflict = is_expected_unique_violation(
            error,
            constraint="uq_trade_intent_idempotency",
            sqlite_columns=(
                "trade_intents.deployment_id",
                "trade_intents.idempotency_key",
            ),
        )
        if not (is_client_conflict or is_key_conflict):
            raise
        existing_intent = (
            _client_intent_conflict(session, principal, request.client_intent_id)
            if is_client_conflict
            else _deployment_key_conflict(session, principal, key)
        )
        if existing_intent is not None:
            raise V1Error(
                409,
                ErrorCode.IDEMPOTENCY_CONFLICT,
                "Trade intent identifier was already used",
                {
                    "resource_type": "trade_intent",
                    "resource_id": str(existing_intent.id),
                },
            )
        raise
    complete_idempotency(
        session,
        claim,
        201,
        "trade_intent",
        str(intent.id),
        {
            "status": "received",
            "execution_enabled": False,
            "readiness_run_id": request.readiness_run_id,
        },
    )
    if commit:
        session.commit()
    else:
        session.flush()
    return TradeIntentAcceptedOut(
        id=intent.id,
        readiness_run_id=request.readiness_run_id,
    )


def public_trade_intents_statement():
    """Base statement for every V1 public/performance intent projection."""
    return select(TradeIntent).where(TradeIntent.is_readiness_test.is_(False))


def cleanup_readiness_intents(
    session: Session,
    readiness_run_id: int,
    *,
    principal: RuntimePrincipal | None = None,
) -> list[int]:
    """Cancel structural readiness rows without deleting evidence references."""
    statement = (
        select(TradeIntent)
        .where(
            TradeIntent.readiness_run_id == readiness_run_id,
            TradeIntent.is_readiness_test.is_(True),
        )
        .order_by(TradeIntent.id)
    )
    if principal is not None:
        statement = statement.where(
            TradeIntent.agent_id == principal.agent_id,
            TradeIntent.agent_version_id == principal.agent_version_id,
            TradeIntent.deployment_id == principal.deployment_id,
        )
    intents = list(session.exec(statement).all())
    processed_at = datetime.now(timezone.utc)
    for intent in intents:
        if intent.status in {"received", "validating", "approved", "ordered"}:
            intent.status = "cancelled"
            intent.processed_at = processed_at
            session.add(intent)
    session.flush()
    return [intent.id for intent in intents]
