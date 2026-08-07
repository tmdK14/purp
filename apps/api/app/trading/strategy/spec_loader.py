"""Load + validate a live agent's active strategy spec (Plan 7, Phase 3B).

The authoritative strategy content for a live agent is its active
:class:`~app.v1.models.AgentVersion` ``strategy_config``. Phase 3B evaluation
requires that content to be a valid, canonical :class:`StrategySpec`; if it is
not, evaluation fails closed (``STRATEGY_SPEC_INVALID``) rather than guessing.
The returned ``spec_hash`` is the compiler's canonical hash, so a run is bound
to the exact spec bytes it evaluated.
"""
from __future__ import annotations

from dataclasses import dataclass

from sqlmodel import Session

from app.schemas.strategy_spec import StrategySpec
from app.services.strategy_compiler import spec_hash as compute_spec_hash
from app.trading.models.live_agent import LiveAgent
from app.v1.live.errors import LiveApiError, LiveErrorCode
from app.v1.models import AgentVersion

__all__ = ["LoadedSpec", "load_active_spec"]


@dataclass(frozen=True, slots=True)
class LoadedSpec:
    spec: StrategySpec
    spec_hash: str
    agent_version: AgentVersion


def load_active_spec(session: Session, live_agent: LiveAgent) -> LoadedSpec:
    """Return the validated active :class:`StrategySpec` for ``live_agent``.

    Fails closed with a typed error if there is no active version or its
    content is not a valid strategy spec.
    """
    version_id = live_agent.active_strategy_version_id
    if version_id is None:
        raise LiveApiError(
            LiveErrorCode.STRATEGY_SPEC_INVALID,
            "agent has no active strategy version",
        )
    version = session.get(AgentVersion, version_id)
    if version is None:
        raise LiveApiError(
            LiveErrorCode.STRATEGY_SPEC_INVALID,
            "active strategy version not found",
        )
    try:
        spec = StrategySpec.model_validate(version.strategy_config)
    except Exception as exc:  # pydantic ValidationError or malformed content
        raise LiveApiError(
            LiveErrorCode.STRATEGY_SPEC_INVALID,
            "active strategy version is not a valid strategy spec",
        ) from exc
    return LoadedSpec(spec=spec, spec_hash=compute_spec_hash(spec), agent_version=version)
