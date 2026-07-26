"""Pre-confirmation preview: what every state-changing command must show the
operator BEFORE asking for confirmation.

Owner-flagged requirement: target, intended change, current environment,
and principal are always printed before confirmation; irreversible commands
(key revoke / revoke-all) are additionally, unmistakably labelled.
"""
from __future__ import annotations

from dataclasses import dataclass

IRREVERSIBLE_LABEL = "IRREVERSIBLE"

# Actions that can never be undone once applied -- see
# `app/v1/admin_routes.py`'s own "IRREVERSIBLE" docstrings for
# `key_revoke`/`key_revoke_all`.
IRREVERSIBLE_ACTIONS = frozenset({"key_revoke", "key_revoke_all"})


@dataclass(frozen=True)
class PreviewInfo:
    target: str
    change: str
    environment: str
    principal: str
    action: str

    @property
    def irreversible(self) -> bool:
        return self.action in IRREVERSIBLE_ACTIONS


def render_preview(info: PreviewInfo) -> str:
    lines = [
        f"Target: {info.target}",
        f"Change: {info.change}",
        f"Environment: {info.environment}",
        f"Principal: {info.principal}",
    ]
    if info.irreversible:
        lines.append(f"WARNING: this action is {IRREVERSIBLE_LABEL} and cannot be undone.")
    return "\n".join(lines)
