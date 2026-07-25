"""Versioned, deployment-bound runtime credential lifecycle."""
from __future__ import annotations

import base64
import hashlib
import hmac
import re
import secrets
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Mapping, Sequence

from sqlalchemy.exc import IntegrityError
from sqlmodel import Session, select

from ..models import AgentDeployment, StrategyAgent
from .audit import record_audit_event
from .errors import ErrorCode, V1Error
from .idempotency import claim_idempotency, complete_idempotency
from .models import AgentApiKey, AgentVersion


KEY_PATTERN = re.compile(r"^purp_(test|live)_([A-Za-z0-9_-]{11})_([A-Za-z0-9_-]{43})$")
LEGACY_KEY_PATTERN = re.compile(r"^(purp_[0-9a-f]{8})\.([A-Za-z0-9_-]{43})$")

CANONICAL_RUNTIME_SCOPES = frozenset(
    {
        "market:read",
        "vault:read",
        "positions:read",
        "risk:read",
        "trade:propose",
        "decision:write",
        "logs:write",
        "credits:read",
        "credits:use",
        "heartbeat:write",
    }
)
FORBIDDEN_RUNTIME_SCOPES = frozenset(
    {
        "withdraw",
        "transfer",
        "vault:admin",
        "risk:increase",
        "key:create",
        "key:rotate",
        "fee:update",
        "owner:update",
    }
)
LEGACY_SCOPE_MAPS = {
    1: {
        "runtime:read": frozenset({"market:read"}),
        "runtime:heartbeat": frozenset({"heartbeat:write"}),
        "runtime:intents:write": frozenset({"trade:propose"}),
        "runtime:events:write": frozenset({"logs:write"}),
    },
}
TERMINAL_DEPLOYMENT_STATUSES = frozenset({"stopped", "killed", "failed"})


@dataclass(frozen=True)
class ParsedAgentKey:
    marker: str
    prefix: str
    secret: str


@dataclass(frozen=True)
class GeneratedKey:
    plaintext: str
    prefix: str
    digest: str
    pepper_version: int
    digest_algorithm: str
    credential_schema_version: int


@dataclass(frozen=True)
class PepperRegistry:
    current_version: int
    secrets: Mapping[int, bytes]

    @property
    def current_secret(self) -> bytes:
        secret = self.secrets.get(self.current_version)
        if not secret:
            raise V1Error(
                503,
                ErrorCode.INVALID_CREDENTIAL,
                "Credential pepper is unavailable",
            )
        return secret

    def secret_for(self, version: int | None) -> bytes:
        if version is None or version not in self.secrets or not self.secrets[version]:
            raise V1Error(
                401,
                ErrorCode.INVALID_CREDENTIAL,
                "Credential pepper is unavailable",
            )
        return self.secrets[version]


@dataclass(frozen=True)
class IssuedCredential:
    record: AgentApiKey
    plaintext: str


def _base64url(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def _as_utc(value: datetime) -> datetime:
    return value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value.astimezone(timezone.utc)


def _now() -> datetime:
    return datetime.now(timezone.utc)


def parse_agent_key(raw: str) -> ParsedAgentKey:
    match = KEY_PATTERN.fullmatch(raw)
    if match is None:
        raise V1Error(401, ErrorCode.INVALID_CREDENTIAL, "Credential format is invalid")
    marker, prefix, secret = match.groups()
    return ParsedAgentKey(marker=marker, prefix=prefix, secret=secret)


def extract_candidate_prefix(raw: str) -> str:
    current = KEY_PATTERN.fullmatch(raw)
    if current is not None:
        return current.group(2)
    legacy = LEGACY_KEY_PATTERN.fullmatch(raw)
    if legacy is not None:
        return legacy.group(1)
    raise V1Error(401, ErrorCode.INVALID_CREDENTIAL, "Credential format is invalid")


def generate_agent_key(environment: str, registry: PepperRegistry) -> GeneratedKey:
    marker = "live" if environment == "restricted_live" else "test"
    prefix = _base64url(secrets.token_bytes(8))
    secret = _base64url(secrets.token_bytes(32))
    plaintext = f"purp_{marker}_{prefix}_{secret}"
    digest = hmac.new(registry.current_secret, plaintext.encode(), hashlib.sha256).hexdigest()
    return GeneratedKey(
        plaintext=plaintext,
        prefix=prefix,
        digest=digest,
        pepper_version=registry.current_version,
        digest_algorithm="HMAC_SHA256",
        credential_schema_version=2,
    )


def verify_credential_digest(
    raw: str,
    record: AgentApiKey,
    registry: PepperRegistry,
) -> bool:
    """Verify only according to stored schema and algorithm metadata."""
    if record.digest_algorithm == "HMAC_SHA256":
        if record.credential_schema_version != 2:
            return False
        secret = registry.secret_for(record.pepper_version)
        candidate = hmac.new(secret, raw.encode(), hashlib.sha256).hexdigest()
    elif record.digest_algorithm == "sha256_legacy":
        if (
            record.credential_schema_version != 1
            or record.legacy_scope_version not in LEGACY_SCOPE_MAPS
        ):
            return False
        candidate = hashlib.sha256(raw.encode()).hexdigest()
    else:
        return False
    return hmac.compare_digest(candidate, record.key_hash)


def normalize_runtime_scopes(
    scopes: Sequence[str],
    *,
    legacy_version: int | None = None,
) -> tuple[str, ...]:
    """Return an immutable sorted scope set, translating legacy scopes narrowly."""
    if not scopes:
        raise V1Error(422, ErrorCode.SCOPE_DENIED, "At least one runtime scope is required")
    requested = {scope.strip() for scope in scopes if scope.strip()}
    if not requested:
        raise V1Error(422, ErrorCode.SCOPE_DENIED, "At least one runtime scope is required")
    if requested & FORBIDDEN_RUNTIME_SCOPES:
        scope = sorted(requested & FORBIDDEN_RUNTIME_SCOPES)[0]
        raise V1Error(422, ErrorCode.SCOPE_DENIED, f"Runtime scope is forbidden: {scope}")
    if legacy_version is None:
        unavailable = requested - CANONICAL_RUNTIME_SCOPES
        if unavailable:
            raise V1Error(
                422,
                ErrorCode.SCOPE_DENIED,
                f"Runtime scope is unavailable: {sorted(unavailable)[0]}",
            )
        return tuple(sorted(requested))

    scope_map = LEGACY_SCOPE_MAPS.get(legacy_version)
    if scope_map is None:
        raise V1Error(422, ErrorCode.SCOPE_DENIED, "Legacy scope version is unsupported")
    unavailable = requested - scope_map.keys()
    if unavailable:
        raise V1Error(
            422,
            ErrorCode.SCOPE_DENIED,
            f"Legacy runtime scope is unavailable: {sorted(unavailable)[0]}",
        )
    translated: set[str] = set()
    for scope in requested:
        translated.update(scope_map[scope])
    return tuple(sorted(translated))


def _validate_binding(
    session: Session,
    *,
    agent: StrategyAgent,
    deployment: AgentDeployment,
) -> AgentVersion:
    if deployment.agent_id != agent.id or deployment.owner_address != agent.owner_address:
        raise V1Error(404, ErrorCode.DEPLOYMENT_UNAVAILABLE, "Deployment is unavailable")
    if agent.archived_at is not None or agent.status == "archived":
        raise V1Error(409, ErrorCode.DEPLOYMENT_UNAVAILABLE, "Archived agent cannot receive credentials")
    if deployment.status in TERMINAL_DEPLOYMENT_STATUSES:
        raise V1Error(409, ErrorCode.DEPLOYMENT_UNAVAILABLE, "Terminal deployment cannot receive credentials")
    if deployment.environment not in {"paper", "shadow", "restricted_live"}:
        raise V1Error(409, ErrorCode.ENVIRONMENT_DENIED, "Deployment environment is unavailable")
    if deployment.agent_version_id is None:
        raise V1Error(409, ErrorCode.DEPLOYMENT_UNAVAILABLE, "Deployment has no active immutable version")
    version = session.get(AgentVersion, deployment.agent_version_id)
    if (
        version is None
        or version.agent_id != agent.id
        or version.activated_at is None
    ):
        raise V1Error(409, ErrorCode.DEPLOYMENT_UNAVAILABLE, "Deployment version is not active")
    return version


def _validate_expiration(expires_at: datetime | None) -> None:
    if expires_at is not None and _as_utc(expires_at) <= _now():
        raise V1Error(422, ErrorCode.CREDENTIAL_EXPIRED, "Credential expiration must be in the future")


def _safe_metadata(record: AgentApiKey) -> dict:
    return {
        "id": record.id,
        "agent_id": record.agent_id,
        "deployment_id": record.deployment_id,
        "key_prefix": record.key_prefix,
        "scopes": list(record.scopes),
        "environment": record.environment,
        "expires_at": record.expires_at.isoformat() if record.expires_at else None,
        "last_used_at": record.last_used_at.isoformat() if record.last_used_at else None,
        "revoked_at": record.revoked_at.isoformat() if record.revoked_at else None,
        "created_at": record.created_at.isoformat(),
        "replacement_key_id": record.replacement_key_id,
        "replaced_key_id": record.replaced_key_id,
    }


def issue_credential(
    session: Session,
    *,
    agent: StrategyAgent,
    deployment: AgentDeployment,
    scopes: Sequence[str],
    expires_at: datetime | None,
    actor_id: str,
    idempotency_key: str,
    registry: PepperRegistry,
    legacy_scope_version: int | None = None,
) -> IssuedCredential:
    _validate_binding(session, agent=agent, deployment=deployment)
    _validate_expiration(expires_at)
    canonical_scopes = normalize_runtime_scopes(scopes, legacy_version=legacy_scope_version)
    payload = {
        "agent_id": agent.id,
        "deployment_id": deployment.id,
        "scopes": list(canonical_scopes),
        "expires_at": _as_utc(expires_at).isoformat() if expires_at else None,
        "legacy_scope_version": legacy_scope_version,
    }
    try:
        claim = claim_idempotency(
            session,
            "wallet",
            actor_id,
            "credentials.create",
            idempotency_key,
            payload,
        )
    except V1Error as error:
        if error.code == ErrorCode.IDEMPOTENCY_REPLAY:
            raise V1Error(
                409,
                ErrorCode.IDEMPOTENCY_REPLAY,
                "Credential was already issued; use the saved key or rotate again",
                error.details,
            ) from error
        raise

    generated = generate_agent_key(deployment.environment, registry)
    record = AgentApiKey(
        agent_id=agent.id,
        deployment_id=deployment.id,
        key_prefix=generated.prefix,
        key_hash=generated.digest,
        scopes=list(canonical_scopes),
        environment=deployment.environment,
        digest_algorithm=generated.digest_algorithm,
        pepper_version=generated.pepper_version,
        credential_schema_version=generated.credential_schema_version,
        legacy_scope_version=1,
        expires_at=_as_utc(expires_at) if expires_at else None,
    )
    session.add(record)
    session.flush()
    safe = _safe_metadata(record)
    record_audit_event(
        session,
        actor_id=actor_id,
        action="api_key.create",
        resource_type="api_key",
        resource_id=record.id,
        after=safe,
        request_id=idempotency_key,
    )
    complete_idempotency(session, claim, 201, "api_key", str(record.id), safe)
    session.commit()
    session.refresh(record)
    return IssuedCredential(record=record, plaintext=generated.plaintext)


def list_credentials(session: Session, *, agent: StrategyAgent) -> list[AgentApiKey]:
    return list(
        session.exec(
            select(AgentApiKey)
            .where(AgentApiKey.agent_id == agent.id)
            .order_by(AgentApiKey.created_at.desc(), AgentApiKey.id.desc())
        ).all()
    )


def rotate_credential(
    session: Session,
    *,
    agent: StrategyAgent,
    deployment: AgentDeployment,
    old_key: AgentApiKey,
    actor_id: str,
    idempotency_key: str,
    registry: PepperRegistry,
) -> IssuedCredential:
    _validate_binding(session, agent=agent, deployment=deployment)
    old_key_id = old_key.id
    locked_old_key = session.exec(
        select(AgentApiKey)
        .where(AgentApiKey.id == old_key_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    ).one_or_none()
    if locked_old_key is None:
        raise V1Error(404, ErrorCode.INVALID_CREDENTIAL, "Credential is unavailable")
    old_key = locked_old_key
    is_legacy = (
        old_key.digest_algorithm == "sha256_legacy"
        and old_key.credential_schema_version == 1
        and old_key.legacy_scope_version in LEGACY_SCOPE_MAPS
    )
    is_current = (
        old_key.digest_algorithm == "HMAC_SHA256"
        and old_key.credential_schema_version == 2
    )
    binding_matches = old_key.deployment_id == deployment.id or (
        is_legacy and old_key.deployment_id is None
    )
    if old_key.agent_id != agent.id or not binding_matches:
        raise V1Error(404, ErrorCode.INVALID_CREDENTIAL, "Credential is unavailable")
    if not (is_legacy or is_current):
        raise V1Error(409, ErrorCode.INVALID_CREDENTIAL, "Credential metadata is unsupported")
    if old_key.environment != deployment.environment:
        raise V1Error(409, ErrorCode.ENVIRONMENT_DENIED, "Credential environment is unavailable")
    payload = {
        "agent_id": agent.id,
        "deployment_id": deployment.id,
        "credential_id": old_key.id,
    }
    try:
        claim = claim_idempotency(
            session,
            "wallet",
            actor_id,
            "credentials.rotate",
            idempotency_key,
            payload,
            use_savepoint=False,
        )
    except V1Error as error:
        if error.code == ErrorCode.IDEMPOTENCY_REPLAY:
            raise V1Error(
                409,
                ErrorCode.IDEMPOTENCY_REPLAY,
                "Credential was already rotated; use the saved replacement or rotate again",
                error.details,
            ) from error
        raise

    try:
        if old_key.revoked_at is not None:
            raise V1Error(409, ErrorCode.CREDENTIAL_REVOKED, "Credential is already revoked")
        _validate_expiration(old_key.expires_at)
        canonical_scopes = normalize_runtime_scopes(
            old_key.scopes,
            legacy_version=old_key.legacy_scope_version if is_legacy else None,
        )
    except V1Error:
        session.rollback()
        raise

    generated = generate_agent_key(deployment.environment, registry)
    replacement = AgentApiKey(
        agent_id=agent.id,
        deployment_id=deployment.id,
        key_prefix=generated.prefix,
        key_hash=generated.digest,
        scopes=list(canonical_scopes),
        environment=deployment.environment,
        digest_algorithm=generated.digest_algorithm,
        pepper_version=generated.pepper_version,
        credential_schema_version=generated.credential_schema_version,
        legacy_scope_version=1,
        expires_at=old_key.expires_at,
        replaced_key_id=old_key.id,
    )
    session.add(replacement)
    try:
        session.flush()
    except IntegrityError as error:
        session.rollback()
        existing_replacement = session.exec(
            select(AgentApiKey).where(AgentApiKey.replaced_key_id == old_key_id)
        ).first()
        if existing_replacement is not None:
            raise V1Error(
                409,
                ErrorCode.CREDENTIAL_REVOKED,
                "Credential is already revoked",
                {"replacement_key_id": existing_replacement.id},
            ) from error
        raise
    before = _safe_metadata(old_key)
    old_key.revoked_at = _now()
    old_key.replacement_key_id = replacement.id
    session.add(old_key)
    safe = _safe_metadata(replacement)
    record_audit_event(
        session,
        actor_id=actor_id,
        action="api_key.rotate",
        resource_type="api_key",
        resource_id=replacement.id,
        before=before,
        after=safe,
        request_id=idempotency_key,
    )
    complete_idempotency(session, claim, 201, "api_key", str(replacement.id), safe)
    session.commit()
    session.refresh(old_key)
    session.refresh(replacement)
    return IssuedCredential(record=replacement, plaintext=generated.plaintext)


def revoke_credential_in_transaction(
    session: Session,
    *,
    agent: StrategyAgent,
    key: AgentApiKey,
    actor_id: str,
) -> AgentApiKey:
    """Perform the revoke mutation + `api_key.revoke` audit staging WITHOUT
    committing. Callers that need the mutation, audit event, and any further
    work (e.g. an idempotency completion) to land in one atomic commit --
    such as the admin revoke controls -- must call this instead of
    `revoke_credential` and commit themselves exactly once.
    """
    if key.agent_id != agent.id:
        raise V1Error(404, ErrorCode.INVALID_CREDENTIAL, "Credential is unavailable")
    if key.revoked_at is not None:
        return key
    before = _safe_metadata(key)
    key.revoked_at = _now()
    session.add(key)
    record_audit_event(
        session,
        actor_id=actor_id,
        action="api_key.revoke",
        resource_type="api_key",
        resource_id=key.id,
        before=before,
        after=_safe_metadata(key),
    )
    return key


def revoke_credential(
    session: Session,
    *,
    agent: StrategyAgent,
    key: AgentApiKey,
    actor_id: str,
) -> AgentApiKey:
    key = revoke_credential_in_transaction(session, agent=agent, key=key, actor_id=actor_id)
    session.commit()
    session.refresh(key)
    return key
