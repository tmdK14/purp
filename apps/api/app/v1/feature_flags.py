"""Backend feature-flag resolution from environment defaults and allowlists."""
from __future__ import annotations

import json
from dataclasses import dataclass
from enum import StrEnum
from typing import TYPE_CHECKING
from uuid import uuid4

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


def set_feature_override_in_transaction(
    session: Session,
    *,
    flag: FeatureFlag,
    subject_type: str,
    subject_id: str,
    enabled: bool,
    actor_id: str,
    idempotency_key: str,
) -> FeatureFlagOverride:
    """Perform the override upsert + `feature_flag.override` audit staging
    WITHOUT committing. Callers that need the mutation, audit event, and any
    further work (e.g. an outer admin-control's idempotency completion) to
    land in one atomic commit -- such as the emergency flag disable/enable
    controls -- must call this instead of `set_feature_override` and commit
    themselves exactly once.
    """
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
    return record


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
    record = set_feature_override_in_transaction(
        session,
        flag=flag,
        subject_type=subject_type,
        subject_id=subject_id,
        enabled=enabled,
        actor_id=actor_id,
        idempotency_key=idempotency_key,
    )
    session.commit()
    # A replay hit returns a `FeatureFlagOverride.model_validate(...)`
    # reconstruction that was never added to this session (see
    # `set_feature_override_in_transaction`'s replay short-circuit) -- only
    # refresh a record this session actually persisted.
    if session.object_session(record) is session:
        session.refresh(record)
    return record


# --- emergency flag enforcement --------------------------------------------
#
# Only these three flags get a GLOBAL DB override that is actually enforced by
# the real gates (deposits, withdrawals, paper trading). Every other flag's
# resolution (per-user / per-agent allowlists, other global overrides handled
# only by ``resolve_feature_flag``) is untouched by this section.
EMERGENCY_FLAGS = frozenset(
    {FeatureFlag.PAPER_TRADING, FeatureFlag.PAPER_DEPOSITS, FeatureFlag.PAPER_WITHDRAWALS}
)


def _require_emergency_flag(flag: FeatureFlag) -> None:
    if flag not in EMERGENCY_FLAGS:
        raise ValueError(
            f"{flag!r} is not an emergency flag; only {sorted(f.value for f in EMERGENCY_FLAGS)} "
            "carry an enforced global override"
        )


@dataclass(frozen=True)
class EmergencyFlagState:
    """The resolved state of one of the three emergency flags.

    ``effective`` is env baseline NARROWED by the global override: a DB
    override may only turn an env-enabled flag off, never force one on that
    the environment has disabled. See :func:`emergency_flag_state`.
    """

    flag: FeatureFlag
    env_baseline: bool
    global_override: bool | None
    effective: bool


def _global_override_row(session: Session, flag: FeatureFlag) -> FeatureFlagOverride | None:
    return session.exec(
        select(FeatureFlagOverride).where(
            FeatureFlagOverride.flag_name == flag.value,
            FeatureFlagOverride.subject_type == "global",
            FeatureFlagOverride.subject_id == "*",
        )
    ).first()


def emergency_flag_state(
    session: Session,
    flag: FeatureFlag,
    *,
    config: "Settings",
) -> EmergencyFlagState:
    """Resolve one emergency flag's effective state.

    ``effective = env_baseline AND (global_override is not False)``: the
    global override can only narrow (disable) an env-enabled flag, never
    force-enable one the environment has disabled. Raises for any flag other
    than the three emergency flags. Deliberately uncached and deliberately not
    caught here -- a DB error must propagate so the caller fails closed
    instead of silently trusting the environment value.
    """
    _require_emergency_flag(flag)
    env_baseline = bool(getattr(config, flag.value))
    override = _global_override_row(session, flag)
    global_override = override.enabled if override is not None else None
    effective = env_baseline and (global_override is not False)
    return EmergencyFlagState(
        flag=flag,
        env_baseline=env_baseline,
        global_override=global_override,
        effective=effective,
    )


def set_emergency_flag_disabled_in_transaction(
    session: Session,
    flag: FeatureFlag,
    *,
    disabled: bool,
    actor_id: str,
    idempotency_key: str | None = None,
    config: "Settings | None" = None,
) -> EmergencyFlagState:
    """Write helper backing the emergency disable/enable controls (Task 11)
    -- WITHOUT committing.

    ``disabled=True`` upserts the GLOBAL override with ``enabled=False``.
    ``disabled=False`` (re-enable) CLEARS the global override row so the
    effective state returns to the environment baseline -- it never persists
    ``enabled=True``, so a DB override can never force-enable a flag the
    environment has disabled. Idempotent either way.

    Callers that need the mutation, audit event, and any further work (e.g.
    an outer admin-control's idempotency completion) to land in one atomic
    commit -- such as the admin controls 9-11 emergency flag endpoints --
    must call this instead of `set_emergency_flag_disabled` and commit
    themselves exactly once.
    """
    _require_emergency_flag(flag)
    if config is None:
        from ..config import settings as config

    key = idempotency_key or f"emergency:{flag.value}:{disabled}:{uuid4()}"
    if disabled:
        set_feature_override_in_transaction(
            session,
            flag=flag,
            subject_type="global",
            subject_id="*",
            enabled=False,
            actor_id=actor_id,
            idempotency_key=key,
        )
    else:
        clear_feature_override_in_transaction(
            session, flag=flag, actor_id=actor_id, idempotency_key=key
        )
    return emergency_flag_state(session, flag, config=config)


def set_emergency_flag_disabled(
    session: Session,
    flag: FeatureFlag,
    *,
    disabled: bool,
    actor_id: str,
    idempotency_key: str | None = None,
    config: "Settings | None" = None,
) -> EmergencyFlagState:
    """Committing wrapper around `set_emergency_flag_disabled_in_transaction`
    for standalone callers (e.g. Task 7A tests, scripts) that are not
    threaded through `execute_admin_control`'s single-commit framework and
    need this call to durably persist on its own.
    """
    state = set_emergency_flag_disabled_in_transaction(
        session,
        flag,
        disabled=disabled,
        actor_id=actor_id,
        idempotency_key=idempotency_key,
        config=config,
    )
    session.commit()
    return state


def clear_feature_override_in_transaction(
    session: Session,
    *,
    flag: FeatureFlag,
    actor_id: str,
    idempotency_key: str,
) -> None:
    """Delete the global override row, if any, restoring the env baseline --
    WITHOUT committing. Callers that need the mutation, audit event, and any
    further work (e.g. an outer admin-control's idempotency completion) to
    land in one atomic commit -- such as the emergency flag enable control --
    must call this instead of `_clear_global_override` and commit themselves
    exactly once.

    A replay of the same idempotency key is a no-op: the audit trail already
    records the clear (or there was never a row to clear), so repeating it
    changes nothing.
    """
    replay_event = session.exec(
        select(AuditEvent).where(
            AuditEvent.action == "feature_flag.override.cleared",
            AuditEvent.request_id == idempotency_key,
            AuditEvent.resource_type == "feature_flag_override",
        )
    ).first()
    if replay_event is not None:
        return

    record = _global_override_row(session, flag)
    if record is None:
        record_audit_event(
            session,
            actor_type="admin",
            actor_id=actor_id,
            action="feature_flag.override.cleared",
            resource_type="feature_flag_override",
            resource_id=0,
            before={},
            after={},
            request_id=idempotency_key,
        )
        return

    before = record.model_dump(mode="json")
    record_id = record.id
    session.delete(record)
    session.flush()
    record_audit_event(
        session,
        actor_type="admin",
        actor_id=actor_id,
        action="feature_flag.override.cleared",
        resource_type="feature_flag_override",
        resource_id=record_id or 0,
        before=before,
        after={},
        request_id=idempotency_key,
    )


def _clear_global_override(
    session: Session,
    *,
    flag: FeatureFlag,
    actor_id: str,
    idempotency_key: str,
) -> None:
    """Committing wrapper around `clear_feature_override_in_transaction`."""
    clear_feature_override_in_transaction(
        session, flag=flag, actor_id=actor_id, idempotency_key=idempotency_key
    )
    session.commit()
