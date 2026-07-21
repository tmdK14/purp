"""Backend feature-flag resolution from environment defaults and allowlists."""
from __future__ import annotations

import json
from dataclasses import dataclass
from enum import StrEnum
from typing import TYPE_CHECKING

from sqlmodel import Session, select

from ..models import AuditEvent
from .audit import record_audit_event
from .models import FeatureFlagOverride

if TYPE_CHECKING:
    from ..config import Settings


class FeatureFlag(StrEnum):
    AGENT_CREATION = "agent_creation_enabled"
    CUSTOM_AGENTS = "custom_agents_enabled"
    TEMPLATE_AGENTS = "template_agents_enabled"
    PAPER_TRADING = "paper_trading_enabled"
    SHADOW_MODE = "shadow_mode_enabled"
    PAPER_DEPOSITS = "paper_deposits_enabled"
    PAPER_WITHDRAWALS = "paper_withdrawals_enabled"
    DEVELOPER_FEES = "developer_fees_enabled"
    RESTRICTED_LIVE = "restricted_live_enabled"
    PUBLIC_LIVE = "public_live_enabled"
    AGENT_NETWORK = "agent_network_enabled"


@dataclass(frozen=True)
class FeatureContext:
    user_id: str | int | None = None
    agent_id: str | int | None = None


def _allowlists(raw: str) -> dict[str, frozenset[str]]:
    try:
        value = json.loads(raw or "{}")
    except (TypeError, json.JSONDecodeError):
        return {}
    if not isinstance(value, dict):
        return {}
    return {
        str(flag): frozenset(str(subject) for subject in subjects)
        for flag, subjects in value.items()
        if isinstance(subjects, list)
    }


def is_feature_enabled(
    flag: FeatureFlag,
    context: FeatureContext | None = None,
    *,
    config: "Settings",
) -> bool:
    """Resolve global default first, then narrowly scoped enable-only allowlists."""
    if bool(getattr(config, flag.value)):
        return True
    context = context or FeatureContext()
    if context.user_id is not None:
        users = _allowlists(config.feature_flag_user_allowlists).get(flag.value, frozenset())
        if str(context.user_id) in users:
            return True
    if context.agent_id is not None:
        agents = _allowlists(config.feature_flag_agent_allowlists).get(flag.value, frozenset())
        if str(context.agent_id) in agents:
            return True
    return False


def resolve_feature_flag(
    session: Session,
    flag: FeatureFlag,
    context: FeatureContext | None = None,
    *,
    config: "Settings",
) -> bool:
    """Resolve agent, user, then global database overrides before environment."""
    context = context or FeatureContext()
    subjects: list[tuple[str, str]] = []
    if context.agent_id is not None:
        subjects.append(("agent", str(context.agent_id)))
    if context.user_id is not None:
        subjects.append(("user", str(context.user_id)))
    subjects.append(("global", "*"))
    for subject_type, subject_id in subjects:
        override = session.exec(
            select(FeatureFlagOverride).where(
                FeatureFlagOverride.flag_name == flag.value,
                FeatureFlagOverride.subject_type == subject_type,
                FeatureFlagOverride.subject_id == subject_id,
            )
        ).first()
        if override is not None:
            return override.enabled
    return is_feature_enabled(flag, context, config=config)


def set_feature_override(
    session: Session,
    *,
    flag: FeatureFlag,
    subject_type: str,
    subject_id: str,
    enabled: bool,
    actor_id: str,
    idempotency_key: str,
) -> FeatureFlagOverride:
    if subject_type not in {"global", "user", "agent"}:
        raise ValueError("subject_type must be global, user, or agent")
    normalized_subject = "*" if subject_type == "global" else str(subject_id)
    replay_event = session.exec(
        select(AuditEvent).where(
            AuditEvent.action == "feature_flag.override",
            AuditEvent.request_id == idempotency_key,
            AuditEvent.resource_type == "feature_flag_override",
        )
    ).first()
    if replay_event is not None:
        return FeatureFlagOverride.model_validate(replay_event.after)
    record = session.exec(
        select(FeatureFlagOverride).where(
            FeatureFlagOverride.flag_name == flag.value,
            FeatureFlagOverride.subject_type == subject_type,
            FeatureFlagOverride.subject_id == normalized_subject,
        )
    ).first()
    before = record.model_dump(mode="json") if record else {}
    if record is None:
        record = FeatureFlagOverride(
            flag_name=flag.value,
            subject_type=subject_type,
            subject_id=normalized_subject,
            enabled=enabled,
            created_by=actor_id,
            idempotency_key=idempotency_key,
        )
    else:
        record.enabled = enabled
        record.created_by = actor_id
        record.idempotency_key = idempotency_key
    session.add(record)
    session.flush()
    record_audit_event(
        session,
        actor_type="admin",
        actor_id=actor_id,
        action="feature_flag.override",
        resource_type="feature_flag_override",
        resource_id=record.id,
        before=before,
        after=record.model_dump(mode="json"),
        request_id=idempotency_key,
    )
    session.commit()
    session.refresh(record)
    return record
