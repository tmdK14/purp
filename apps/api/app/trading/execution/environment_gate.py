"""Shared environment dispatch gate for the live execution path.

One authoritative decision, used by every layer that previously carried its own
hard ``!= "testnet"`` guard (HTTP route, submission coordinator, signer dispatch
client). Testnet dispatch is always permitted; mainnet dispatch is permitted
ONLY when the deployment is explicitly and completely armed:

* ``settings.environment == "production"``           (deployment identity)
* ``settings.lighter_environment == "mainnet"``      (venue binding)
* ``settings.live_submission_enabled is True``       (master live switch)
* ``settings.mainnet_account_index >= 0``            (resolved, not sentinel)
* ``settings.mainnet_api_key_index >= 0``            (resolved, not sentinel)

Any other environment string, or any missing condition, raises
:class:`EnvironmentNotDispatchable` BEFORE anything is persisted or transmitted.
This module never reads credentials and never logs secret material.
"""

from __future__ import annotations

from typing import Any

__all__ = [
    "EnvironmentNotDispatchable",
    "assert_environment_dispatchable",
    "mainnet_arming_status",
]


class EnvironmentNotDispatchable(Exception):
    """Refused: the requested environment may not be dispatched to from this
    deployment. The message carries only environment names and boolean arming
    state -- never a credential, token, or payload."""

    def __init__(self, environment: str, reasons: list[str]) -> None:
        self.environment = environment
        self.reasons = tuple(reasons)
        super().__init__(
            f"refusing dispatch for environment={environment!r}: "
            + "; ".join(reasons)
        )


def mainnet_arming_status(settings: Any) -> list[str]:
    """Return the list of UNMET conditions for mainnet dispatch (empty == armed).

    Fail closed: any missing/odd settings attribute counts as unmet.
    """
    reasons: list[str] = []
    if getattr(settings, "environment", "") != "production":
        reasons.append("deployment environment is not 'production'")
    if getattr(settings, "lighter_environment", "") != "mainnet":
        reasons.append("lighter_environment is not 'mainnet'")
    if not bool(getattr(settings, "live_submission_enabled", False)):
        reasons.append("live_submission_enabled is false (master live switch off)")
    if int(getattr(settings, "mainnet_account_index", -1)) < 0:
        reasons.append("mainnet_account_index is unresolved")
    if int(getattr(settings, "mainnet_api_key_index", -1)) < 0:
        reasons.append("mainnet_api_key_index is unresolved")
    return reasons


def assert_environment_dispatchable(environment: str, settings: Any) -> str:
    """Return ``environment`` when dispatch to it is permitted, else raise
    :class:`EnvironmentNotDispatchable`.

    * ``"testnet"`` is always dispatchable (unchanged behavior), but only when
      the deployment's own ``lighter_environment`` is testnet -- a production/
      mainnet deployment must never quietly submit testnet commands and vice
      versa (environment binding, both directions).
    * ``"mainnet"`` requires every arming condition in
      :func:`mainnet_arming_status`.
    * Anything else is refused outright.
    """
    if environment == "testnet":
        bound = getattr(settings, "lighter_environment", "testnet")
        if bound != "testnet":
            raise EnvironmentNotDispatchable(
                environment,
                [f"deployment is bound to lighter_environment={bound!r}"],
            )
        return environment
    if environment == "mainnet":
        reasons = mainnet_arming_status(settings)
        if reasons:
            raise EnvironmentNotDispatchable(environment, reasons)
        return environment
    raise EnvironmentNotDispatchable(
        environment, ["unknown environment (expected 'testnet' or 'mainnet')"]
    )
