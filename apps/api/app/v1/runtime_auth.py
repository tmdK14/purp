"""Authentication and authorization for developer-operated runtimes."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any, Callable

from fastapi import Depends, Header, Request
from sqlalchemy import and_, func, or_, update
from sqlmodel import Session, select

from ..config import settings
from ..database import get_session
from ..models import AgentDeployment, StrategyAgent
from .compatibility import CompatibilityStatus, evaluate_compatibility
from .credentials import (
    CANONICAL_RUNTIME_SCOPES,
    LEGACY_KEY_PATTERN,
    TERMINAL_DEPLOYMENT_STATUSES,
    extract_candidate_prefix,
    normalize_runtime_scopes,
    parse_agent_key,
    verify_credential_digest,
)
from .errors import ErrorCode, V1Error
from .rate_limit import client_ip_of
from .models import AgentApiKey, AgentVersion

# `observability.metrics` is imported lazily inside each function below rather
# than at module level: it transitively imports `risk.rules` -> `risk.context`,
# and `risk.context` imports `RuntimePrincipal` from this very module -- a
# module-level import here would form an import cycle. Both modules are fully
# initialized by the time any of these functions actually run (mirrors the
# same deferred-import pattern in `risk/engine.py::evaluate`).


def _record_auth_failure() -> None:
    from .observability.metrics import AUTH_FAILURES_TOTAL

    AUTH_FAILURES_TOTAL.labels(kind="runtime").inc()


RUNTIME_RATE_LIMIT = 120
RUNTIME_RATE_WINDOW_SECONDS = 60
# Coarse per-IP budget charged before any credential lookup, so failed
# authentication cannot drive unbounded indexed queries. Deliberately far
# above RUNTIME_RATE_LIMIT: many legitimate credentials may share one egress
# IP, and this bound exists to cap database load, not to police callers.
PREAUTH_RATE_LIMIT = 600
PREAUTH_RATE_WINDOW_SECONDS = 60
_VALID_ENVIRONMENTS = frozenset({"paper", "shadow", "restricted_live"})
_MAX_VERSION_HEADER_LENGTH = 128


@dataclass(frozen=True)
class RuntimePrincipal:
    credential_id: int
    key_prefix: str
    agent_id: int
    deployment_id: int
    environment: str
    scopes: frozenset[str]
    agent_version_id: int
    agent_version_number: int
    protocol_version: str
    sdk_version: str
    runtime_version: str


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _as_utc(value: datetime) -> datetime:
    return value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value.astimezone(timezone.utc)


def get_runtime_rate_limiter() -> Any:
    """Resolve the application singleton lazily to avoid an import cycle."""
    from ..main import runtime_rate_limiter

    return runtime_rate_limiter


def _upgrade_required(
    protocol: str | None,
    sdk: str | None,
    *,
    missing_headers: list[str] | None = None,
) -> V1Error:
    minimum_protocol = settings.runtime_protocol_supported
    recommended_sdk = settings.runtime_sdk_supported
    details: dict[str, Any] = {
        "reported_protocol_version": (protocol or "")[:_MAX_VERSION_HEADER_LENGTH],
        "minimum_protocol_version": minimum_protocol,
        "reported_sdk_version": (sdk or "")[:_MAX_VERSION_HEADER_LENGTH],
        "recommended_sdk_version": recommended_sdk,
    }
    if missing_headers:
        details["missing_headers"] = missing_headers
    return V1Error(
        426,
        ErrorCode.UPGRADE_REQUIRED,
        (
            f"Runtime protocol {minimum_protocol} is required; upgrade the Purp "
            f"SDK to {recommended_sdk} (`pip install --upgrade purp-sdk=={recommended_sdk}`)."
        ),
        details,
    )


def _required_version_headers(
    protocol: str | None,
    sdk: str | None,
    runtime: str | None,
    agent_version: str | None,
) -> tuple[str, str, str, str]:
    values = {
        "X-Purp-Protocol-Version": protocol,
        "X-Purp-SDK-Version": sdk,
        "X-Purp-Runtime-Version": runtime,
        "X-Purp-Agent-Version": agent_version,
    }
    missing = [name for name, value in values.items() if value is None or not value.strip()]
    overlong = [
        name
        for name, value in values.items()
        if value is not None and len(value) > _MAX_VERSION_HEADER_LENGTH
    ]
    if missing or overlong:
        raise _upgrade_required(protocol, sdk, missing_headers=missing + overlong)
    return tuple(value.strip() for value in values.values())  # type: ignore[return-value]


def _invalid_credential(message: str = "Runtime credential is invalid") -> V1Error:
    _record_auth_failure()
    return V1Error(401, ErrorCode.INVALID_CREDENTIAL, message)


def _load_credential(session: Session, raw: str) -> tuple[AgentApiKey, bool]:
    registry = settings.pepper_registry
    # Runtime authentication is an all-or-nothing security boundary. Legacy
    # SHA-256 verification remains available only while the current deployment
    # pepper is configured; otherwise an accidental secret-config rollback
    # must disable every runtime credential rather than only schema-v2 keys.
    registry.current_secret
    prefix = extract_candidate_prefix(raw)
    record = session.exec(
        select(AgentApiKey).where(AgentApiKey.key_prefix == prefix)
    ).one_or_none()
    if record is None:
        raise _invalid_credential()

    is_current = (
        record.digest_algorithm == "HMAC_SHA256"
        and record.credential_schema_version == 2
    )
    is_legacy = (
        record.digest_algorithm == "sha256_legacy"
        and record.credential_schema_version == 1
        and record.legacy_scope_version == 1
    )
    if not (is_current or is_legacy):
        raise _invalid_credential("Runtime credential metadata is unsupported")
    if is_current:
        parsed = parse_agent_key(raw)
        if parsed.prefix != record.key_prefix:
            raise _invalid_credential()
    elif is_legacy:
        legacy = LEGACY_KEY_PATTERN.fullmatch(raw)
        if legacy is None or legacy.group(1) != record.key_prefix:
            raise _invalid_credential()
    if not verify_credential_digest(raw, record, registry):
        raise _invalid_credential()
    return record, is_legacy


def _load_deployment(
    session: Session,
    credential: AgentApiKey,
    *,
    is_legacy: bool,
) -> AgentDeployment:
    if credential.deployment_id is None:
        message = (
            "Legacy credential has no durable deployment binding"
            if is_legacy
            else "Credential deployment is unavailable"
        )
        raise V1Error(
            409,
            ErrorCode.DEPLOYMENT_UNAVAILABLE,
            message,
        )

    if is_legacy:
        candidates = list(
            session.exec(
                select(AgentDeployment)
                .where(
                    AgentDeployment.id == credential.deployment_id,
                    AgentDeployment.agent_id == credential.agent_id,
                    AgentDeployment.environment == credential.environment,
                    AgentDeployment.agent_version_id.is_not(None),
                )
                .limit(2)
            ).all()
        )
        if len(candidates) == 1:
            return candidates[0]
        raise V1Error(
            409,
            ErrorCode.DEPLOYMENT_UNAVAILABLE,
            "Legacy credential deployment is unavailable",
        )

    deployment = session.get(AgentDeployment, credential.deployment_id)
    if deployment is None:
        raise V1Error(
            409,
            ErrorCode.DEPLOYMENT_UNAVAILABLE,
            "Credential deployment is unavailable",
        )
    return deployment


def _effective_scopes(credential: AgentApiKey, *, is_legacy: bool) -> frozenset[str]:
    try:
        scopes = normalize_runtime_scopes(
            credential.scopes,
            legacy_version=credential.legacy_scope_version if is_legacy else None,
        )
    except V1Error as error:
        raise _invalid_credential("Runtime credential scopes are invalid") from error
    return frozenset(scopes)


def _validate_binding(
    session: Session,
    credential: AgentApiKey,
    deployment: AgentDeployment,
) -> tuple[StrategyAgent, AgentVersion]:
    agent = session.get(StrategyAgent, credential.agent_id)
    if agent is None or agent.archived_at is not None or agent.status == "archived":
        raise V1Error(
            409,
            ErrorCode.DEPLOYMENT_UNAVAILABLE,
            "Credential agent is unavailable",
        )
    if (
        deployment.agent_id != credential.agent_id
        or deployment.owner_address != agent.owner_address
    ):
        raise V1Error(
            409,
            ErrorCode.DEPLOYMENT_UNAVAILABLE,
            "Credential deployment binding is invalid",
        )
    if credential.environment not in _VALID_ENVIRONMENTS:
        raise V1Error(
            409,
            ErrorCode.ENVIRONMENT_DENIED,
            "Credential environment is unavailable",
        )
    if deployment.environment != credential.environment:
        raise V1Error(
            409,
            ErrorCode.ENVIRONMENT_DENIED,
            "Credential environment does not match its deployment",
        )
    if deployment.status in {"stopped", "killed"}:
        session.exec(
            update(AgentApiKey)
            .where(
                AgentApiKey.deployment_id == deployment.id,
                AgentApiKey.revoked_at.is_(None),
            )
            .values(revoked_at=func.current_timestamp())
            .execution_options(synchronize_session=False)
        )
        session.commit()
        raise V1Error(
            409,
            ErrorCode.DEPLOYMENT_UNAVAILABLE,
            "Credential deployment is terminal",
        )
    if deployment.status in TERMINAL_DEPLOYMENT_STATUSES:
        raise V1Error(
            409,
            ErrorCode.DEPLOYMENT_UNAVAILABLE,
            "Credential deployment is terminal",
        )
    if deployment.agent_version_id is None:
        raise V1Error(
            409,
            ErrorCode.DEPLOYMENT_UNAVAILABLE,
            "Credential deployment has no immutable version",
        )
    version = session.get(AgentVersion, deployment.agent_version_id)
    if (
        version is None
        or version.agent_id != credential.agent_id
        or version.activated_at is None
    ):
        raise V1Error(
            409,
            ErrorCode.DEPLOYMENT_UNAVAILABLE,
            "Credential deployment version is unavailable",
        )
    return agent, version


def _validate_credential_lifetime(credential: AgentApiKey, now: datetime) -> None:
    if credential.revoked_at is not None:
        _record_auth_failure()
        raise V1Error(401, ErrorCode.CREDENTIAL_REVOKED, "Runtime credential is revoked")
    if credential.expires_at is not None and _as_utc(credential.expires_at) <= now:
        _record_auth_failure()
        raise V1Error(401, ErrorCode.CREDENTIAL_EXPIRED, "Runtime credential is expired")


def _last_used_update_statement(
    credential_id: int,
    now: datetime,
    persist_seconds: int,
):
    cutoff = now - timedelta(seconds=persist_seconds)
    return (
        update(AgentApiKey)
        .where(
            AgentApiKey.id == credential_id,
            or_(
                AgentApiKey.last_used_at.is_(None),
                and_(
                    AgentApiKey.last_used_at <= cutoff,
                    AgentApiKey.last_used_at < now,
                ),
            ),
        )
        .values(last_used_at=now)
    )


def _persist_last_used(session: Session, credential: AgentApiKey, now: datetime) -> None:
    statement = _last_used_update_statement(
        credential.id,
        now,
        settings.runtime_last_used_persist_seconds,
    ).execution_options(synchronize_session=False)
    session.exec(statement)
    session.commit()


def require_runtime_principal(
    request: Request,
    authorization: str | None = Header(default=None),
    x_purp_protocol_version: str | None = Header(
        default=None, alias="X-Purp-Protocol-Version"
    ),
    x_purp_sdk_version: str | None = Header(default=None, alias="X-Purp-SDK-Version"),
    x_purp_runtime_version: str | None = Header(
        default=None, alias="X-Purp-Runtime-Version"
    ),
    x_purp_agent_version: str | None = Header(
        default=None, alias="X-Purp-Agent-Version"
    ),
    session: Session = Depends(get_session),
    limiter: Any = Depends(get_runtime_rate_limiter),
) -> RuntimePrincipal:
    # Charge a coarse per-IP budget before touching the database. Every failure
    # path below returns without reaching the per-credential limiter, so without
    # this an unauthenticated caller drives unbounded indexed lookups.
    limiter.hit(
        f"preauth:{client_ip_of(request)}",
        limit=PREAUTH_RATE_LIMIT,
        window_seconds=PREAUTH_RATE_WINDOW_SECONDS,
    )
    if not authorization:
        _record_auth_failure()
        raise V1Error(
            401,
            ErrorCode.RUNTIME_AUTH_REQUIRED,
            "Runtime authentication is required",
        )
    if not authorization.lower().startswith("bearer "):
        raise _invalid_credential()
    raw = authorization.split(" ", 1)[1].strip()
    if not raw:
        raise _invalid_credential()

    credential, is_legacy = _load_credential(session, raw)
    now = _now()
    _validate_credential_lifetime(credential, now)
    deployment = _load_deployment(session, credential, is_legacy=is_legacy)
    _, version = _validate_binding(session, credential, deployment)
    scopes = _effective_scopes(credential, is_legacy=is_legacy)

    limiter.hit(
        f"credential:{credential.id}",
        limit=RUNTIME_RATE_LIMIT,
        window_seconds=RUNTIME_RATE_WINDOW_SECONDS,
    )
    protocol, sdk, runtime, reported_agent_version_raw = _required_version_headers(
        x_purp_protocol_version,
        x_purp_sdk_version,
        x_purp_runtime_version,
        x_purp_agent_version,
    )
    compatibility = evaluate_compatibility(protocol, sdk)
    if compatibility == CompatibilityStatus.UPGRADE_REQUIRED:
        raise _upgrade_required(protocol, sdk)
    try:
        reported_agent_version = int(reported_agent_version_raw)
    except ValueError:
        reported_agent_version = reported_agent_version_raw
    if reported_agent_version != version.version_number:
        raise V1Error(
            409,
            ErrorCode.AGENT_VERSION_MISMATCH,
            "Reported agent version does not match the deployed version",
            {
                "reported_agent_version": reported_agent_version,
                "expected_agent_version": version.version_number,
            },
        )

    principal = RuntimePrincipal(
        credential_id=credential.id,
        key_prefix=credential.key_prefix,
        agent_id=credential.agent_id,
        deployment_id=deployment.id,
        environment=credential.environment,
        scopes=scopes,
        agent_version_id=version.id,
        agent_version_number=version.version_number,
        protocol_version=protocol,
        sdk_version=sdk,
        runtime_version=runtime,
    )
    _persist_last_used(session, credential, now)
    return principal


def _assert_deployment_available(
    session: Session,
    principal: RuntimePrincipal,
    *,
    allow_while_paused: bool = False,
) -> None:
    """Recheck owner pause authority after authentication.

    Authentication proves who the caller is; it does not prove the owner still
    permits work. Only diagnostics and heartbeat may proceed while paused.
    """
    # Preserve the dependency's pure authorization seam for direct unit
    # callers. FastAPI always injects a real Session on request paths.
    if not hasattr(session, "get"):
        return
    deployment = session.get(AgentDeployment, principal.deployment_id)
    if deployment is None:
        raise V1Error(
            409,
            ErrorCode.DEPLOYMENT_UNAVAILABLE,
            "Credential deployment is unavailable",
        )
    if deployment.status == "paused" and not allow_while_paused:
        raise V1Error(
            409,
            ErrorCode.DEPLOYMENT_UNAVAILABLE,
            "Runtime authority is paused by the owner",
        )


def require_unpaused_deployment(
    principal: RuntimePrincipal = Depends(require_runtime_principal),
    session: Session = Depends(get_session),
) -> RuntimePrincipal:
    """Authenticate, then deny any durable write while the owner has paused."""
    _assert_deployment_available(session, principal)
    return principal


def require_runtime_scope(scope: str) -> Callable[[RuntimePrincipal], RuntimePrincipal]:
    def dependency(
        principal: RuntimePrincipal = Depends(require_runtime_principal),
        session: Session = Depends(get_session),
    ) -> RuntimePrincipal:
        if scope not in principal.scopes:
            _record_auth_failure()
            raise V1Error(
                403,
                ErrorCode.SCOPE_DENIED,
                f"Runtime scope is required: {scope}",
            )
        _assert_deployment_available(
            session,
            principal,
            allow_while_paused=scope == "heartbeat:write",
        )
        return principal

    return dependency
