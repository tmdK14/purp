"""Ownership/subaccount binding validation (Plan 5 correction #1).

The ``live06ownbind01`` backfill only binds live agents with an unambiguous
owner. This module reports every ambiguous / unbound case so it can be manually
remediated, and it is exercised by tests. Ambiguous records remain WITHOUT an
ACTIVE binding and therefore fail authorization/readiness closed — the backfill
never guesses when the source is ambiguous.
"""
from __future__ import annotations

from dataclasses import dataclass, field

from sqlmodel import Session, select

from app.models import StrategyAgent
from app.trading.models.live_agent import LiveAgent
from app.trading.models.ownership import (
    LiveAgentOwnershipBinding,
    LiveAgentSubaccountBinding,
)

_ARCHIVED_OR_REVOKED = frozenset({"ARCHIVED", "REVOKED"})


@dataclass(slots=True)
class BindingValidationReport:
    agents_without_owner_binding: list[int] = field(default_factory=list)
    agents_missing_strategy_owner: list[int] = field(default_factory=list)
    conflicting_owner_records: list[int] = field(default_factory=list)
    duplicate_active_subaccount_bindings: list[tuple[str, int]] = field(default_factory=list)
    provisioned_without_subaccount_binding: list[int] = field(default_factory=list)
    archived_or_revoked_with_active_binding: list[int] = field(default_factory=list)
    cross_environment_subaccount_bindings: list[int] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not any(
            (
                self.agents_without_owner_binding,
                self.agents_missing_strategy_owner,
                self.conflicting_owner_records,
                self.duplicate_active_subaccount_bindings,
                self.provisioned_without_subaccount_binding,
                self.archived_or_revoked_with_active_binding,
                self.cross_environment_subaccount_bindings,
            )
        )


def validate_bindings(session: Session) -> BindingValidationReport:
    report = BindingValidationReport()
    agents = session.exec(select(LiveAgent)).all()

    for la in agents:
        owner_bindings = session.exec(
            select(LiveAgentOwnershipBinding).where(
                LiveAgentOwnershipBinding.live_agent_id == la.id,
                LiveAgentOwnershipBinding.transfer_state == "ACTIVE",
            )
        ).all()

        sa = session.get(StrategyAgent, la.agent_id)
        if sa is None or sa.owner_user_id is None:
            report.agents_missing_strategy_owner.append(la.id)

        if len(owner_bindings) == 0:
            # Ambiguous / unbound -> remains fail-closed; must be remediated.
            report.agents_without_owner_binding.append(la.id)
        elif len(owner_bindings) > 1:
            report.conflicting_owner_records.append(la.id)
        elif sa is not None and sa.owner_user_id is not None and (
            owner_bindings[0].owner_user_id != sa.owner_user_id
        ):
            report.conflicting_owner_records.append(la.id)

        # Provisioned (has a venue account index) but no ACTIVE subaccount binding.
        sub_bindings = session.exec(
            select(LiveAgentSubaccountBinding).where(
                LiveAgentSubaccountBinding.live_agent_id == la.id,
                LiveAgentSubaccountBinding.status == "ACTIVE",
            )
        ).all()
        if la.venue_account_index is not None and not any(
            b.environment == la.environment for b in sub_bindings
        ):
            report.provisioned_without_subaccount_binding.append(la.id)

        # An archived/revoked agent should not retain an ACTIVE owner binding.
        if la.state in _ARCHIVED_OR_REVOKED and owner_bindings:
            report.archived_or_revoked_with_active_binding.append(la.id)

        # A subaccount binding must be in the agent's own environment.
        for b in sub_bindings:
            if b.environment != la.environment:
                report.cross_environment_subaccount_bindings.append(la.id)

    # Duplicate ACTIVE subaccount bindings for the same (environment, index).
    subs = session.exec(
        select(LiveAgentSubaccountBinding).where(
            LiveAgentSubaccountBinding.status == "ACTIVE"
        )
    ).all()
    seen: dict[tuple[str, int], int] = {}
    for b in subs:
        pair = (b.environment, b.subaccount_index)
        if pair in seen and seen[pair] != b.live_agent_id:
            report.duplicate_active_subaccount_bindings.append(pair)
        seen[pair] = b.live_agent_id

    return report
