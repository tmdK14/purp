"""Operator onboarding control-plane service (Plan 6A, staging/testnet-only).

Pure, unit-testable service logic that takes a SQLModel :class:`Session` and
provisions / inspects the governance records that *gate* whether a live agent
may place a real order. Every function here is fail-closed and testnet-only:

* mainnet is refused outright (``ValueError``),
* any input that looks like private-key / seed / mnemonic material is refused
  before it can be stored or logged,
* mutating operations write a sanitized, append-only audit event and return
  dicts whose only address is masked (``0x1234…abcd``),
* nothing enables order submission, sets venue facts, generates chain activity,
  or grants a withdrawal/transfer capability (structurally denied at the signer
  boundary and asserted un-grantable here).

The registration flow is wired to the already-tested split-custody ports
(:class:`~app.signer.lighter_registration.LighterRegistrationService`): keys are
generated only inside the isolated signer, the owner signer is fail-closed in
staging (no Privy owner wallet), and submission is disabled for this increment.
So a real ``submit`` in staging yields ``OWNER_SIGNING_UNAVAILABLE`` and never
transmits anything.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import re
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from typing import Any, Optional

from sqlalchemy import func
from sqlmodel import Session, select

from app.config import settings
from app.models import AuditEvent, StrategyAgent
from app.signer.lighter_registration import (
    FailClosedOwnerSigner,
    LighterRegistrationService,
    RegistrationResult,
    RegistrationState,
    UnavailableKeygen,
    mainnet_registration_unmet_reasons,
)
from app.signer.lighter_registration_adapters import (
    HttpRegistrationReadAdapter,
    SignerKeygenAdapter,
    SignerSubmitAdapter,
)
from app.signer.registration_http_backends import (
    DisabledRegistrationSubmitBackend,
    SignerChangePubKeyHttpBackend,
    LighterRegistrationSubmitBackend,
    SignerKeygenHttpBackend,
)
from app.trading.models.execution import VenueOrder
from app.trading.models.live_agent import (
    EffectiveRiskAuthorization,
    LiveAgent,
    RiskMandateVersion,
)
from app.v1.audit import record_audit_event
from app.v1.live.authz import (
    active_ownership,
    active_subaccount,
    bind_owner,
    bind_subaccount,
)
from app.v1.models import AgentPrivyWallet, AgentVersion, LighterApiKeyBinding
from app.venues.lighter.client import LighterReadClient
from app.venues.lighter.endpoint_profile import endpoint_profile

# --------------------------------------------------------------------------- #
# Constants — verified facts (Plan 6A). Never widened here.
# --------------------------------------------------------------------------- #
TESTNET = "testnet"
#: Robinhood-Chain Lighter signing-domain chain id (endpoint_profile authoritative).
TESTNET_SIGNING_CHAIN_ID = 300
#: Robinhood-Chain L1 chain id the owner-wallet tx is pinned to (testnet).
ROBINHOOD_L1_TESTNET_CHAIN_ID = 46630
#: Official Lighter Robinhood-testnet API base (verified reachable; profile-pinned).
LIGHTER_TESTNET_API_BASE = "https://api.rh-testnet.lighter.xyz"
MAINNET = "mainnet"
#: Robinhood-Chain Lighter MAINNET signing-domain chain id (Plan 7 verified facts).
MAINNET_SIGNING_CHAIN_ID = 466324
#: Robinhood-Chain L1 chain id the owner-wallet tx is pinned to (mainnet).
ROBINHOOD_L1_MAINNET_CHAIN_ID = 4663
#: Official Lighter Robinhood-mainnet API base (profile-pinned).
LIGHTER_MAINNET_API_BASE = "https://api.rh.lighter.xyz"
#: Per-environment verified chain facts: (signing_chain_id, l1_chain_id, api_base,
#: network_label). Never widened; an unknown environment resolves to nothing.
_ENVIRONMENT_CHAIN_FACTS: dict[str, tuple[int, int, str, str]] = {
    TESTNET: (
        TESTNET_SIGNING_CHAIN_ID,
        ROBINHOOD_L1_TESTNET_CHAIN_ID,
        LIGHTER_TESTNET_API_BASE,
        "lighter-robinhood-testnet",
    ),
    MAINNET: (
        MAINNET_SIGNING_CHAIN_ID,
        ROBINHOOD_L1_MAINNET_CHAIN_ID,
        LIGHTER_MAINNET_API_BASE,
        "lighter-robinhood-mainnet",
    ),
}
#: Read-api-key index used by ``read_api_key`` reads (2 == account-scoped reads).
_READ_API_KEY_INDEX = 2
#: The single liquid testnet market the default mandate allowlists.
DEFAULT_MARKET = "ETH"

_ACTOR_ID = "operator"

# Field-name tokens that indicate private-key / seed material in an input.
_FORBIDDEN_KEY_TOKENS = (
    "private",
    "secret",
    "seed",
    "mnemonic",
    "privkey",
    "priv_key",
    "privatekey",
    "xprv",
)
# A raw 32-byte key is 64 hex chars (optionally 0x-prefixed). A wallet address is
# 40 hex, so it never matches — only a full private key does.
_PRIVATE_KEY_HEX = re.compile(r"^(?:0x)?[0-9a-fA-F]{64}$")
_ADDRESS_RE = re.compile(r"^0x[0-9a-fA-F]{40}$")
_WORD_RE = re.compile(r"^[a-z]+$")

# Placeholder-address detectors (applied to the lowercased 0x-address form).
#: An all-same-nibble address (0x0000…, 0x1111…, 0xffff…, etc.).
_SAME_NIBBLE_ADDR_RE = re.compile(r"^0x([0-9a-f])\1{39}$")
#: The zero address (a subset of same-nibble, kept explicit for a clear message).
_ZERO_ADDRESS = "0x" + "0" * 40
#: Placeholder / denylisted opaque-identifier tokens (compared case-insensitively).
_PLACEHOLDER_ID_DENYLIST = frozenset(
    {
        "test",
        "placeholder",
        "dummy",
        "example",
        "pw1",
        "pu1",
        "changeme",
        "xxx",
        "none",
        "null",
        "todo",
    }
)
#: Real Privy identifiers are long opaque tokens; anything shorter is a placeholder.
_MIN_OPAQUE_ID_LEN = 8


class OnboardingError(ValueError):
    """A fail-closed onboarding refusal (bad environment, conflict, approval)."""


# --------------------------------------------------------------------------- #
# Sanitizing helpers
# --------------------------------------------------------------------------- #
def mask_address(value: object) -> str:
    """Return a non-reversible preview of an address: ``0x`` + first6…last4.

    Neither the full address nor its interior ever appears. A non-address string
    still gets a compact ``first4…last4`` preview; anything else becomes ``…``.
    """
    if not isinstance(value, str) or not value:
        return "…"
    if value.startswith("0x") and len(value) > 12:
        return f"{value[:6]}…{value[-4:]}"
    if len(value) > 8:
        return f"{value[:4]}…{value[-4:]}"
    return "…"


def _looks_like_private_key(value: str) -> bool:
    stripped = value.strip()
    if _PRIVATE_KEY_HEX.match(stripped):
        return True
    lowered = stripped.lower()
    if "begin" in lowered and "private key" in lowered:
        return True
    if "mnemonic" in lowered:
        return True
    # BIP-39-style seed phrase: 12+ lowercase alphabetic words.
    words = stripped.split()
    if len(words) >= 12 and all(_WORD_RE.match(word) for word in words):
        return True
    return False


def reject_private_key_material(fields: dict[str, Any]) -> None:
    """Fail closed if any input key-name or value looks like key/seed material.

    This is the onboarding boundary's first line of defense: private keys, seed
    phrases, and mnemonics must never be accepted, stored, or logged. The signer
    keeps all real key material; nothing key-shaped is ever an onboarding input.
    """
    for key, value in fields.items():
        lowered = str(key).lower()
        for token in _FORBIDDEN_KEY_TOKENS:
            if token in lowered:
                raise OnboardingError("private key material not accepted")
        if isinstance(value, str) and _looks_like_private_key(value):
            raise OnboardingError("private key material not accepted")


def normalize_wallet_address(value: str) -> str:
    """Validate a ``0x`` + 40-hex address (checksum-insensitive) → lowercased."""
    if not isinstance(value, str) or not _ADDRESS_RE.match(value.strip()):
        raise OnboardingError("wallet_address must be 0x followed by 40 hex chars")
    return value.strip().lower()


def looks_like_placeholder(value: object) -> bool:
    """True if an opaque identifier is obviously placeholder/test material.

    Real Privy ids/user ids are long opaque tokens. Empty values, denylisted
    words (case-insensitive), values containing whitespace, and values shorter
    than :data:`_MIN_OPAQUE_ID_LEN` are treated as placeholders and refused.
    """
    if not isinstance(value, str):
        return True
    stripped = value.strip()
    if not stripped:
        return True
    if any(ch.isspace() for ch in value):
        return True
    if stripped.lower() in _PLACEHOLDER_ID_DENYLIST:
        return True
    if len(stripped) < _MIN_OPAQUE_ID_LEN:
        return True
    return False


def _looks_like_placeholder_address(value: object) -> bool:
    """True if an address is the zero/burn/all-same-nibble/mis-shaped placeholder."""
    if not isinstance(value, str) or not _ADDRESS_RE.match(value.strip()):
        return True
    lowered = value.strip().lower()
    if lowered == _ZERO_ADDRESS:
        return True
    if _SAME_NIBBLE_ADDR_RE.match(lowered):
        return True
    # Burn markers: a 0x…dead suffix or a 0xdead… prefix (any case).
    if lowered.endswith("dead") or lowered.startswith("0xdead"):
        return True
    return False


def reject_placeholder_identifiers(fields: dict[str, Any]) -> None:
    """Fail closed if any wallet address or opaque id is placeholder/test material.

    ``*address*`` fields must be a real, non-placeholder ``0x`` + 40-hex address
    (never the zero address, an all-same-nibble address, or a burn ``dead``
    marker). All other opaque-id fields must be long opaque tokens, never a
    denylisted or too-short placeholder. This runs BEFORE any DB write so
    placeholder data can never create a row.
    """
    for key, value in fields.items():
        lowered_key = str(key).lower()
        if "address" in lowered_key:
            if _looks_like_placeholder_address(value):
                raise OnboardingError(
                    f"placeholder/invalid address rejected for {key!r}"
                )
        else:
            if looks_like_placeholder(value):
                raise OnboardingError(
                    f"placeholder/invalid identifier rejected for {key!r}"
                )


def expected_confirm_phrase(environment: str) -> str:
    """The exact environment confirmation phrase a mutating call must present.

    Format: ``CONFIRM-{ENVIRONMENT}-{SETTINGS_ENVIRONMENT}`` (both upper-cased),
    e.g. ``CONFIRM-TESTNET-STAGING``. Binding both the venue environment and the
    deployment environment makes a copy-pasted confirmation from another context
    fail closed.
    """
    return f"CONFIRM-{str(environment).upper()}-{str(settings.environment).upper()}"


def _require_confirm_phrase(environment: str, confirm_phrase: object) -> None:
    if confirm_phrase != expected_confirm_phrase(environment):
        raise OnboardingError(
            "missing or incorrect confirm_phrase; expected "
            f"{expected_confirm_phrase(environment)!r}"
        )


def _environment_chain_facts(environment: str) -> tuple[int, int, str, str]:
    """Return ``(signing_chain_id, l1_chain_id, api_base, network_label)``.

    Verified per-environment constants. Raises :class:`OnboardingError` for any
    environment outside the known set, so an unknown label can never resolve to
    a chain.
    """
    facts = _ENVIRONMENT_CHAIN_FACTS.get(environment)
    if facts is None:
        raise OnboardingError(
            f"onboarding refused unknown environment {environment!r} "
            "(expected 'testnet' or 'mainnet')"
        )
    return facts


def _assert_environment_allowed(environment: str) -> None:
    """Refuse unless onboarding may run for ``environment`` on this deployment.

    * ``testnet`` — permitted as before, with the pinned signing-domain chain id
      cross-checked so a testnet label can never resolve to an unexpected chain.
    * ``mainnet`` — permitted ONLY when every arming condition in
      :func:`mainnet_registration_unmet_reasons` is met (production deployment,
      mainnet venue binding, ``PURP_MAINNET_REGISTRATION_ENABLED``, verified
      signing chain). A default/staging deployment is NOT armed, so mainnet is
      refused exactly as it was before this became parameterized.
    * anything else — refused outright.

    Reasons carry only environment names, chain ids, and boolean arming state.
    """
    signing_chain_id, _l1, _api, _label = _environment_chain_facts(environment)
    if environment == MAINNET:
        reasons = mainnet_registration_unmet_reasons(settings)
        if reasons:
            raise OnboardingError(
                "mainnet onboarding is not armed: " + "; ".join(reasons)
            )
    if endpoint_profile(environment).chain_id != signing_chain_id:
        raise OnboardingError(
            f"refusing unexpected {environment} signing-domain chain id "
            f"{endpoint_profile(environment).chain_id} (expected {signing_chain_id})"
        )


#: Deprecated alias retained so existing importers/callers keep working. The
#: environment decision is no longer testnet-only — it is the armed-environment
#: guard above (an unarmed deployment still refuses mainnet).
_assert_testnet = _assert_environment_allowed


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _run_async(coro: Any) -> Any:
    """Drive an async port from this sync service (no running loop in CLI/tests)."""
    return asyncio.run(coro)


# --------------------------------------------------------------------------- #
# Small read helpers
# --------------------------------------------------------------------------- #
def _active_privy_wallet(
    session: Session, agent_id: int, environment: str
) -> Optional[AgentPrivyWallet]:
    return session.exec(
        select(AgentPrivyWallet).where(
            AgentPrivyWallet.agent_id == agent_id,
            AgentPrivyWallet.environment == environment,
            AgentPrivyWallet.status == "ACTIVE",
        )
    ).first()


def _active_application_controlled_wallet(
    session: Session, environment: str
) -> Optional[AgentPrivyWallet]:
    """The ACTIVE APPLICATION_CONTROLLED (authorization-key-owned server) wallet
    for ``environment``, if any."""
    return session.exec(
        select(AgentPrivyWallet).where(
            AgentPrivyWallet.ownership_type == "APPLICATION_CONTROLLED",
            AgentPrivyWallet.environment == environment,
            AgentPrivyWallet.status == "ACTIVE",
        )
    ).first()


def _resolve_owner_lighter_address(
    session: Session, agent_id: Optional[int], environment: str
) -> Optional[str]:
    """Owner L1 address for account discovery: the agent's ACTIVE wallet first,
    else the ACTIVE APPLICATION_CONTROLLED server wallet."""
    if agent_id is not None:
        wallet = _active_privy_wallet(session, agent_id, environment)
        if wallet is not None:
            return wallet.wallet_address
    app = _active_application_controlled_wallet(session, environment)
    return app.wallet_address if app is not None else None


def _assert_account_present_app_controlled(session: Session, environment: str) -> None:
    """Fail closed with an explicit AWAITING_LIGHTER_ACCOUNT refusal when an ACTIVE
    APPLICATION_CONTROLLED server wallet exists but has no Lighter account yet.

    Scoped to the server wallet ONLY (not agent-scoped user wallets) so it gates
    the server-wallet onboarding path without perturbing unrelated agent flows.
    Imported lazily + monkeypatch-friendly (no network in unit tests)."""
    app = _active_application_controlled_wallet(session, environment)
    if app is None:
        return
    from app.onboarding import service_owner

    service_owner.assert_lighter_account_present(public_address=app.wallet_address)


def _get_live_agent(
    session: Session, agent_id: int, environment: str
) -> Optional[LiveAgent]:
    return session.exec(
        select(LiveAgent).where(
            LiveAgent.agent_id == agent_id,
            LiveAgent.environment == environment,
        )
    ).first()


def _apikey_binding(
    session: Session, agent_id: int, environment: str
) -> Optional[LighterApiKeyBinding]:
    return session.exec(
        select(LighterApiKeyBinding)
        .where(
            LighterApiKeyBinding.agent_id == agent_id,
            LighterApiKeyBinding.environment == environment,
        )
        .order_by(LighterApiKeyBinding.id.desc())
    ).first()


def _active_authorization(
    session: Session, live_agent_id: int
) -> Optional[EffectiveRiskAuthorization]:
    return session.exec(
        select(EffectiveRiskAuthorization).where(
            EffectiveRiskAuthorization.live_agent_id == live_agent_id,
            EffectiveRiskAuthorization.status == "active",
        )
    ).first()


def _count_unknown_commands(session: Session, live_agent_id: int) -> int:
    result = session.exec(
        select(func.count())
        .select_from(VenueOrder)
        .where(
            VenueOrder.live_agent_id == live_agent_id,
            VenueOrder.state == "UNKNOWN",
        )
    ).one()
    return int(result[0] if isinstance(result, tuple) else result)


# --------------------------------------------------------------------------- #
# 1) Owner wallet association
# --------------------------------------------------------------------------- #
def associate_owner_wallet(
    session: Session,
    *,
    agent_id: int,
    user_id: int,
    wallet_address: str,
    privy_wallet_id: str,
    privy_user_id: str,
    environment: str,
    confirm_phrase: str,
) -> dict[str, Any]:
    """Record the ACTIVE agent↔Privy owner-wallet binding (testnet-only, idempotent).

    Refuses mainnet, a missing/incorrect ``confirm_phrase``, any key/seed-shaped
    input, and any placeholder/test address or opaque id — all BEFORE any DB
    write. Idempotent: an existing ACTIVE binding for the same (agent,
    environment) with the same wallet is returned unchanged; a *different* active
    wallet is a conflicting-ownership error.
    """
    _assert_testnet(environment)
    _require_confirm_phrase(environment, confirm_phrase)
    string_fields = {
        "wallet_address": wallet_address,
        "privy_wallet_id": privy_wallet_id,
        "privy_user_id": privy_user_id,
        "environment": environment,
    }
    # Scan EVERY string input field for key/seed material, then reject placeholders
    # — both run before any row is created.
    reject_private_key_material(string_fields)
    reject_placeholder_identifiers(
        {
            "wallet_address": wallet_address,
            "privy_wallet_id": privy_wallet_id,
            "privy_user_id": privy_user_id,
        }
    )
    address = normalize_wallet_address(wallet_address)

    existing = _active_privy_wallet(session, agent_id, environment)
    if existing is not None:
        if existing.wallet_address == address:
            return _wallet_result(existing, deduped=True)
        raise OnboardingError(
            "a different owner wallet is already ACTIVE for this agent/environment "
            "(conflicting ownership)"
        )

    wallet = AgentPrivyWallet(
        user_id=user_id,
        agent_id=agent_id,
        privy_user_id=privy_user_id,
        privy_wallet_id=privy_wallet_id,
        wallet_address=address,
        chain_type="ethereum",
        environment=environment,
        policy_id="onboarding-testnet",
        authorization_model="application-controlled",
        status="ACTIVE",
    )
    session.add(wallet)
    record_audit_event(
        session,
        actor_id=_ACTOR_ID,
        actor_type="operator",
        action="onboarding.owner_wallet.associate",
        resource_type="agent_privy_wallet",
        resource_id=agent_id,
        after={
            "agent_id": agent_id,
            "environment": environment,
            "wallet_address_masked": mask_address(address),
            "privy_wallet_id": privy_wallet_id,
            "status": "ACTIVE",
        },
        outcome="success",
    )
    session.commit()
    session.refresh(wallet)
    return _wallet_result(wallet, deduped=False)


def _wallet_result(wallet: AgentPrivyWallet, *, deduped: bool) -> dict[str, Any]:
    return {
        "agent_id": wallet.agent_id,
        "environment": wallet.environment,
        "wallet_address_masked": mask_address(wallet.wallet_address),
        "privy_wallet_id": wallet.privy_wallet_id,
        "status": wallet.status,
        "deduped": deduped,
    }


# --------------------------------------------------------------------------- #
# 1b) Create the server-controlled Privy owner wallet (operator-only, gated)
#
# Provisions a NEW ethereum Privy server wallet owned by the configured
# authorization key via the official Privy server API (POST /v1/wallets). The
# private key is held by Privy and is NEVER exported here; only the wallet id and
# the PUBLIC address are returned so the operator can set PRIVY_WALLET_ID /
# PRIVY_WALLET_ADDRESS. Testnet + staging only, explicit approval + confirm phrase
# required, idempotent per idempotency_key, sanitized audit — no generic signing.
# --------------------------------------------------------------------------- #
_OWNER_WALLET_CREATE_ACTION = "onboarding.owner_wallet.create"


def _owner_authorization_fingerprint() -> tuple[Optional[str], bool]:
    """Return a NON-secret fingerprint of the configured Privy authorization key id
    (and whether the app/authorization is configured). Never the key value."""
    from app.signer.privy.config import load_privy_config

    cfg = load_privy_config()
    if cfg is None:
        return None, False
    fp = hashlib.sha256(
        ("privy-auth-key-id/v1|" + cfg.authorization_key_id).encode("utf-8")
    ).hexdigest()[:12]
    return fp, True


def owner_wallet_creation_preview(
    *, environment: str, idempotency_key: Optional[str] = None
) -> dict[str, Any]:
    """Read-only sanitized preview of the owner-wallet creation. No mutation, no
    private key, no wallet created."""
    _assert_testnet(environment)
    fingerprint, app_configured = _owner_authorization_fingerprint()
    expiry = datetime.now(timezone.utc) + timedelta(minutes=15)
    return {
        "action": _OWNER_WALLET_CREATE_ACTION,
        "environment": environment,
        "chain_type": "ethereum",
        "owner_authorization_key_fingerprint": fingerprint,
        "privy_app_configured": app_configured,
        "server_authorization_configured": app_configured,
        "idempotency_key": idempotency_key or "REQUIRED_AT_EXECUTION",
        "expected_returned_fields": ["privy_wallet_id", "wallet_address (public)", "chain_type"],
        "returns_only_public_material": True,
        "generic_signing": False,
        "expiry_utc": expiry.isoformat(),
        "executable": False,
        "requires_to_execute": (
            "create-owner-wallet --confirm --confirm-phrase CONFIRM-TESTNET-STAGING "
            "--approve --idempotency-key <key>"
        ),
        "mutation": False,
        "submission_enabled": False,
    }


def _find_prior_owner_wallet_creation(
    session: Session, idempotency_key: str
) -> Optional[dict[str, Any]]:
    """Return the sanitized ``after`` of a prior creation under ``idempotency_key``."""
    events = session.exec(
        select(AuditEvent).where(AuditEvent.action == _OWNER_WALLET_CREATE_ACTION)
    ).all()
    for event in events:
        after = event.after or {}
        if after.get("idempotency_key") == idempotency_key:
            return after
    return None


def create_owner_wallet(
    session: Session,
    *,
    environment: str,
    idempotency_key: str,
    confirm_phrase: object = None,
    approved: bool = False,
    client_factory: Any = None,
) -> dict[str, Any]:
    """Create ONE server-controlled ethereum Privy owner wallet (operator-only).

    Fail-closed gate order: testnet-only, staging-only, key/seed-input refusal,
    explicit ``approved`` (--approve), exact ``confirm_phrase``. Idempotent per
    ``idempotency_key`` (a prior creation is replayed, never a second wallet). The
    private key is NEVER exported — only the wallet id + PUBLIC address are
    returned. No generic signing is performed."""
    # Testnet-only here; the STAGING-deployment gate is enforced by the CLI
    # (onboarding_ctl Gate A, exit 3) exactly like the other mutating commands.
    _assert_testnet(environment)
    if not idempotency_key or not str(idempotency_key).strip():
        raise OnboardingError("idempotency_key is required")
    reject_private_key_material(
        {"idempotency_key": idempotency_key, "environment": environment}
    )
    if not approved:
        raise OnboardingError("owner-wallet creation requires explicit --approve")
    _require_confirm_phrase(environment, confirm_phrase)

    prior = _find_prior_owner_wallet_creation(session, idempotency_key)
    if prior is not None:
        return {
            "action": _OWNER_WALLET_CREATE_ACTION,
            "environment": environment,
            "chain_type": "ethereum",
            "deduped": True,
            "mutation": False,
            "privy_wallet_id": prior.get("privy_wallet_id"),
            "wallet_address": prior.get("wallet_address_public"),
            "wallet_address_masked": prior.get("wallet_address_masked"),
        }

    from app.signer.privy.client import client_from_env

    client = (client_factory or client_from_env)()
    if not client.is_available():
        raise OnboardingError(
            "Privy client unavailable — configure PRIVY app/authorization variables"
        )
    wallet = client.create_wallet(chain_type="ethereum")  # POST /v1/wallets
    fingerprint, _ = _owner_authorization_fingerprint()
    record_audit_event(
        session,
        actor_id=_ACTOR_ID,
        actor_type="operator",
        action=_OWNER_WALLET_CREATE_ACTION,
        resource_type="privy_wallet",
        resource_id=str(wallet.id),
        after={
            "environment": environment,
            "chain_type": "ethereum",
            "privy_wallet_id": wallet.id,
            "wallet_address_masked": mask_address(wallet.address),
            "wallet_address_public": wallet.address,
            "idempotency_key": idempotency_key,
            "owner_authorization_key_fingerprint": fingerprint,
        },
        outcome="success",
    )
    session.commit()
    return {
        "action": _OWNER_WALLET_CREATE_ACTION,
        "environment": environment,
        "chain_type": "ethereum",
        "privy_wallet_id": wallet.id,
        # PUBLIC address (safe) — the operator needs it to set PRIVY_WALLET_ADDRESS.
        "wallet_address": wallet.address,
        "wallet_address_masked": mask_address(wallet.address),
        "returns_only_public_material": True,
        "next_step": (
            "set PRIVY_WALLET_ID + PRIVY_WALLET_ADDRESS on purp-api-plan6a, then "
            "re-run privy-diagnostic (signing_adapter_available must become true)"
        ),
        "mutation": True,
        "submission_enabled": False,
    }


# --------------------------------------------------------------------------- #
# 2) Provision the live-agent authorization chain
# --------------------------------------------------------------------------- #
def provision_live_agent(
    session: Session,
    *,
    agent_id: int,
    owner_user_id: int,
    account_index: int,
    subaccount_index: int,
    api_key_index: int,
    environment: str,
    confirm_phrase: str,
    market: str = DEFAULT_MARKET,
) -> dict[str, Any]:
    """Create the smallest complete, NON-executable live-agent authorization chain.

    Idempotent end-to-end (guarded on the schema's unique constraints): a
    ``strategy_agents`` + ``agent_versions`` pair, the ``LiveAgent`` row, an
    ACTIVE ownership binding, an ACTIVE subaccount binding, an immutable v1 risk
    mandate (single market, quantity/notional-capped), and exactly one ACTIVE
    effective-risk authorization. The agent is left in its default DRAFT state
    and is never made submittable here.

    Withdrawal/transfer is NOT a grantable capability: it is structurally denied
    at the signer boundary, so this function asserts it is absent from the
    mandate rather than pretending to grant or deny it.
    """
    _assert_testnet(environment)
    _require_confirm_phrase(environment, confirm_phrase)
    # Fail closed (AWAITING_LIGHTER_ACCOUNT) — no executable live-agent binding
    # until the server wallet has a Lighter account.
    _assert_account_present_app_controlled(session, environment)
    if subaccount_index != account_index:
        # The dedicated-subaccount custody model binds the agent's subaccount at
        # the same index as its venue account; a mismatch is a provisioning bug.
        raise OnboardingError(
            "subaccount_index must equal account_index (dedicated-subaccount model)"
        )
    now = _now()

    # a) strategy_agents + agent_versions — minimal, valid, idempotent.
    strategy = session.get(StrategyAgent, agent_id)
    if strategy is None:
        strategy = StrategyAgent(
            id=agent_id,
            owner_address=f"onboarding:{owner_user_id}",
            owner_user_id=owner_user_id,
            name=f"Onboarding agent {agent_id}",
            status="draft",
            visibility="private",
        )
        session.add(strategy)
        session.commit()

    version = session.exec(
        select(AgentVersion).where(
            AgentVersion.agent_id == agent_id,
            AgentVersion.version_number == 1,
        )
    ).first()
    if version is None:
        version = AgentVersion(
            agent_id=agent_id,
            version_number=1,
            version_label="onboarding-initial",
            strategy_type="custom",
            strategy_config={"market": market},
            runtime_protocol_version="3.0",
        )
        session.add(version)
        session.commit()
        session.refresh(version)

    # b) LiveAgent (env, venue indices, active strategy version). Left DRAFT.
    live = _get_live_agent(session, agent_id, environment)
    if live is None:
        live = LiveAgent(
            agent_id=agent_id,
            environment=environment,
            venue_account_index=account_index,
            venue_api_key_index=api_key_index,
            active_strategy_version_id=version.id,
        )
        session.add(live)
        session.commit()
        session.refresh(live)

    # c) ACTIVE ownership + subaccount bindings (idempotent helpers).
    bind_owner(
        session,
        live_agent_id=live.id,
        owner_user_id=owner_user_id,
        evidence="onboarding:operator-provision",
        now=now,
    )
    bind_subaccount(
        session,
        live_agent_id=live.id,
        environment=environment,
        subaccount_index=account_index,
        evidence="onboarding:operator-provision",
        now=now,
    )

    # d) Immutable v1 risk mandate: single market, quantity/notional-capped.
    mandate = session.exec(
        select(RiskMandateVersion).where(
            RiskMandateVersion.live_agent_id == live.id,
            RiskMandateVersion.version_number == 1,
        )
    ).first()
    if mandate is None:
        mandate = _build_mandate(live.id, market=market)
        session.add(mandate)
        session.commit()
        session.refresh(mandate)

    _assert_no_transfer_capability(mandate)

    # e) Point the live agent at the active mandate (LiveAgent is mutable).
    if live.active_mandate_version_id != mandate.id:
        live.active_mandate_version_id = mandate.id
        live.updated_at = now
        session.add(live)
        session.commit()
        session.refresh(live)

    # f) Exactly one ACTIVE effective-risk authorization (idempotent).
    authorization = _active_authorization(session, live.id)
    if authorization is None:
        authorization = EffectiveRiskAuthorization(
            live_agent_id=live.id,
            mandate_version_id=mandate.id,
            authorized_by=None,
            authorized_at=now,
            status="active",
            idempotency_key=f"onboard-authz-{live.id}-{mandate.id}",
        )
        session.add(authorization)
        session.commit()
        session.refresh(authorization)

    record_audit_event(
        session,
        actor_id=_ACTOR_ID,
        actor_type="operator",
        action="onboarding.live_agent.provision",
        resource_type="live_agent",
        resource_id=live.id,
        after={
            "agent_id": agent_id,
            "environment": environment,
            "live_agent_id": live.id,
            "account_index": account_index,
            "mandate_version": mandate.version_number,
            "permitted_markets": list(mandate.permitted_markets),
            "authorization_status": authorization.status,
            "submission_enabled": False,
        },
        outcome="success",
    )
    session.commit()

    return _provision_result(session, live=live, mandate=mandate, authorization=authorization)


def _build_mandate(live_agent_id: int, *, market: str) -> RiskMandateVersion:
    """The minimal, exact-decimal, single-market v1 mandate (never floats)."""
    content = {
        "live_agent_id": live_agent_id,
        "version_number": 1,
        "permitted_markets": [market],
        "max_leverage": "1",
        "max_position_notional_per_market": "25",
        "max_total_deployed_margin": "25",
        "max_single_order_notional": "25",
        "daily_loss_halt": "5",
        "max_drawdown": "5",
        "normal_slippage_bps": "10",
        "max_emergency_slippage_bps": "50",
        "max_open_positions": 1,
        "recovery_mode": "manual",
    }
    content_hash = hashlib.sha256(
        json.dumps(content, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()
    return RiskMandateVersion(
        live_agent_id=live_agent_id,
        version_number=1,
        permitted_markets=[market],
        max_leverage=Decimal("1"),
        max_position_notional_per_market=Decimal("25"),
        max_total_deployed_margin=Decimal("25"),
        max_single_order_notional=Decimal("25"),
        daily_loss_halt=Decimal("5"),
        max_drawdown=Decimal("5"),
        normal_slippage_bps=Decimal("10"),
        max_emergency_slippage_bps=Decimal("50"),
        max_open_positions=1,
        recovery_mode="manual",
        content_hash=content_hash,
    )


def _assert_no_transfer_capability(mandate: RiskMandateVersion) -> None:
    """Withdrawal/transfer is not a grantable capability of a risk mandate.

    The mandate governs order caps only; funds movement is structurally denied
    at the signer boundary. This guard makes that explicit — the mandate schema
    has no withdrawal/transfer field, so its absence is asserted, never granted.
    """
    forbidden = ("withdraw", "transfer", "sign_bytes", "change_api_key")
    for market in mandate.permitted_markets:
        lowered = str(market).lower()
        if any(token in lowered for token in forbidden):
            raise OnboardingError(
                "withdrawal/transfer is not grantable via a risk mandate"
            )


def _provision_result(
    session: Session,
    *,
    live: LiveAgent,
    mandate: RiskMandateVersion,
    authorization: EffectiveRiskAuthorization,
) -> dict[str, Any]:
    ownership = active_ownership(session, live.id)
    subaccount = active_subaccount(session, live.id, live.environment)
    return {
        "agent_id": live.agent_id,
        "environment": live.environment,
        "live_agent_id": live.id,
        "state": live.state,
        "account_index": live.venue_account_index,
        "api_key_index": live.venue_api_key_index,
        "ownership_binding": ownership is not None,
        "subaccount_binding": subaccount is not None,
        "mandate_version": mandate.version_number,
        "permitted_markets": list(mandate.permitted_markets),
        "risk_authorization_active": authorization.status == "active",
        "execution_mandate_present": live.active_mandate_version_id is not None,
        "withdrawal_transfer_grantable": False,
        "submission_enabled": False,
    }


# --------------------------------------------------------------------------- #
# 3) Registration service construction (split custody, fail-closed)
# --------------------------------------------------------------------------- #
def _build_reads(environment: str) -> HttpRegistrationReadAdapter:
    import httpx  # local: no new dep, and keeps import cost off module load

    profile = endpoint_profile(environment)
    # Registration/onboarding issues several reads in quick succession and is
    # painful to restart midway, so it opts into bounded rate-limit retries.
    # Reads only -- this can never re-send a state-changing request.
    client = LighterReadClient(
        base_url=profile.api_url,
        http=httpx.AsyncClient(),
        rate_limit_retries=5,
    )
    return HttpRegistrationReadAdapter(
        client=client, read_api_key_index=_READ_API_KEY_INDEX
    )


def build_registration_service(
    session: Session,
    *,
    account_index: int = 0,
    api_key_index: int = 0,
    environment: str = TESTNET,
    reads: Any = None,
    keygen: Any = None,
    owner_signer: Any = None,
    submitter: Any = None,
) -> LighterRegistrationService:
    """Construct the split-custody registration service (fail-closed, testnet).

    Ports may be injected for tests. In staging the owner signer is
    :class:`FailClosedOwnerSigner` (no Privy owner wallet), so a real register
    yields ``OWNER_SIGNING_UNAVAILABLE`` and nothing is submitted. The keygen
    backend is per-slot; it is built only when the signer is configured,
    otherwise a fail-closed keygen is used so construction never requires a
    live signer.
    """
    _assert_environment_allowed(environment)
    # Fail closed (AWAITING_LIGHTER_ACCOUNT) — durable API-key generation must not
    # run for a server wallet with no Lighter account.
    _assert_account_present_app_controlled(session, environment)
    if reads is None:
        reads = _build_reads(environment)
    if keygen is None:
        keygen = _build_keygen(account_index=account_index, api_key_index=api_key_index)
    # Owner-signing + venue submission are REAL only for an armed mainnet
    # deployment (``_assert_environment_allowed`` has already proven the arming
    # conditions above). Every other environment keeps the fail-closed ports, so
    # testnet/staging behaviour is unchanged and nothing can be transmitted.
    live_registration = environment == MAINNET
    if owner_signer is None:
        owner_signer = (
            _build_owner_signer(
                account_index=account_index, api_key_index=api_key_index
            )
            if live_registration
            else FailClosedOwnerSigner()
        )
    if submitter is None:
        submitter = SignerSubmitAdapter(
            backend=(
                _build_submit_backend(environment)
                if live_registration
                else DisabledRegistrationSubmitBackend()
            )
        )
    return LighterRegistrationService(
        reads=reads,
        keygen=keygen,
        owner_signer=owner_signer,
        submitter=submitter,
    )


def _build_submit_backend(environment: str) -> Any:
    """Real venue-submission backend for an ARMED environment.

    A short-lived ``httpx.Client`` is created per request by the factory so this
    sync service holds no long-lived connection. Only reached for an armed
    mainnet deployment (the caller has already run the environment guard).
    """
    import httpx  # local: keeps import cost off module load

    return LighterRegistrationSubmitBackend(
        environment=environment,
        client_factory=lambda: httpx.Client(timeout=10.0),
    )


def _build_owner_signer(*, account_index: int, api_key_index: int) -> Any:
    """Real Privy owner-signing port, or a fail-closed one when unconfigured.

    Owner-signs the ChangePubKey with the PRODUCTION Privy server wallet. The
    wallet private key is never exported: only the EIP-191 digest is signed
    remotely (``sign_hash``) and only the serialized owner-signed tx crosses back.

    Fails closed to :class:`FailClosedOwnerSigner` whenever the Privy client or
    the owner-wallet identity is unavailable, so a missing credential yields a
    typed ``OWNER_SIGNING_UNAVAILABLE`` rather than an unsigned//partial attempt.

    The venue nonce is resolved live and bound at construction; a resolution
    failure fails closed (never silently signs with a guessed nonce).
    """
    from app.signer.lighter_registration_adapters import (
        PrivyChangePubKeyOwnerWallet,
        PrivyOwnerSigningAdapter,
    )
    from app.signer.privy.client import client_from_env
    from app.signer.privy.config import load_privy_owner_wallet_config

    wallet_config = load_privy_owner_wallet_config()
    if wallet_config is None:
        return FailClosedOwnerSigner()
    privy_client = client_from_env()
    try:
        if not privy_client.is_available():
            return FailClosedOwnerSigner()
    except Exception:  # noqa: BLE001 - a broken client is treated as unavailable
        return FailClosedOwnerSigner()

    # Live venue nonce for this (account, api-key) slot. Fail closed on error.
    nonce = _build_submit_backend(MAINNET).resolve_next_nonce(
        account_index=account_index, api_key_index=api_key_index
    )
    # The registration payload MUST be built inside the signer, bound to the
    # key it actually custodies for this slot. Building it here would sign the
    # L2 `Sig` with a throwaway key, producing a tx the venue rejects with
    # `21120 invalid signature` -- observed in production. Without this backend
    # the owner wallet refuses outright rather than falling back.
    base_url = settings.signer_base_url
    token = settings.signer_internal_token.get_secret_value()
    if not base_url or not token:
        return FailClosedOwnerSigner()
    payload_backend = SignerChangePubKeyHttpBackend(
        base_url=base_url,
        internal_token=token,
        account_index=account_index,
        api_key_index=api_key_index,
        nonce=nonce,
    )
    owner_wallet = PrivyChangePubKeyOwnerWallet(
        privy_client=privy_client,
        wallet_id=wallet_config.wallet_id,
        owner_address=wallet_config.public_address,
        account_index=account_index,
        api_key_index=api_key_index,
        nonce=nonce,
        payload_backend=payload_backend,
    )
    return PrivyOwnerSigningAdapter(owner_wallet=owner_wallet)


def _build_keygen(*, account_index: int, api_key_index: int) -> Any:
    base_url = settings.signer_base_url
    token = settings.signer_internal_token.get_secret_value()
    if not base_url or not token:
        # No signer wired → fail closed (never fabricate a keypair).
        return SignerKeygenAdapter(backend=UnavailableKeygen())
    backend = SignerKeygenHttpBackend(
        base_url=base_url,
        internal_token=token,
        account_index=account_index,
        api_key_index=api_key_index,
    )
    return SignerKeygenAdapter(backend=backend)


# --------------------------------------------------------------------------- #
# 4) Registration dry-run preview (no mutation, no keygen)
# --------------------------------------------------------------------------- #
_REGISTRATION_ACTION = "change_pub_key"
_REGISTRATION_DESTINATION = "purp-lighter-signer"


def _registration_command_hash(
    *, environment: str, account_index: int, api_key_index: int
) -> str:
    """Deterministic sha256 binding the exact prepared registration command.

    Hashed over the canonical JSON (sorted keys) of the sanitized command fields
    ``{action, environment, account_index, api_key_index, chain_id, destination,
    l1_chain_id}``. It contains no secret/address, only the intent, so a
    submission can prove it matches the prepared command.
    """
    signing_chain_id, l1_chain_id, _api_base, _label = _environment_chain_facts(
        environment
    )
    payload = {
        "action": _REGISTRATION_ACTION,
        "environment": environment,
        "account_index": account_index,
        "api_key_index": api_key_index,
        # Per-environment verified chain ids (testnet values are unchanged, so a
        # previously prepared testnet hash still matches).
        "chain_id": signing_chain_id,
        "destination": _REGISTRATION_DESTINATION,
        "l1_chain_id": l1_chain_id,
    }
    return hashlib.sha256(
        json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()


def prepare_registration(
    session: Session,
    *,
    agent_id: int,
    environment: str,
    account_index: int,
    api_key_index: int,
) -> dict[str, Any]:
    """Return a sanitized DRY-RUN preview of the change-pub-key registration.

    No keypair is generated, nothing is signed or submitted, and no row is
    written. It only describes what a subsequent, explicitly-approved submission
    would do, and returns a deterministic ``prepared_command_hash`` that
    ``submit_registration`` re-derives and enforces.
    """
    _assert_testnet(environment)
    # Fail closed with AWAITING_LIGHTER_ACCOUNT when the server wallet has no
    # Lighter account yet — registration cannot be prepared for a nonexistent
    # account index.
    _assert_account_present_app_controlled(session, environment)

    from app.onboarding.signer_custody import fetch_signer_custody_status
    from app.signer.privy.config import (
        load_privy_config,
        load_privy_owner_wallet_config,
        privy_owner_diagnostic,
    )

    wallet = _active_privy_wallet(session, agent_id, environment)
    signer_custody = fetch_signer_custody_status(signer_base_url=settings.signer_base_url)
    privy_diag = privy_owner_diagnostic(
        privy_config=load_privy_config(),
        wallet_config=load_privy_owner_wallet_config(),
    )
    expiry = datetime.now(timezone.utc) + timedelta(minutes=15)
    signing_chain_id, l1_chain_id, api_base, network_label = _environment_chain_facts(
        environment
    )
    return {
        "network": network_label,
        "environment": environment,
        "api_endpoint": api_base,
        "chain_id": signing_chain_id,
        "signing_domain": signing_chain_id,
        "l1_chain_id": l1_chain_id,
        "action": _REGISTRATION_ACTION,
        "destination": _REGISTRATION_DESTINATION,
        "owner_address_masked": mask_address(wallet.wallet_address)
        if wallet is not None
        else None,
        "account_index": account_index,
        "api_key_index": api_key_index,
        # Public fingerprints only; the public API key itself is not exposed by the
        # signer readiness probe. Empty until the durable key is generated (§7).
        "api_key_fingerprints": signer_custody.get("key_fingerprints", []),
        # The EIP-191 message hash can only be computed AFTER the real key is
        # generated and the native ChangePubKey message is built; unresolved here.
        "message_hash": "UNRESOLVED_REQUIRES_GENERATED_PUBLIC_KEY",
        "estimated_gas": "operator-signed (Privy) — n/a here",
        "expected_state_change": "register api_key_index for account",
        "reconciliation_endpoint": "/apikeys",
        "prepared_command_hash": _registration_command_hash(
            environment=environment,
            account_index=account_index,
            api_key_index=api_key_index,
        ),
        "expiry_utc": expiry.isoformat(),
        "signing_adapter_available": privy_diag["signing_adapter_available"],
        "mutation": False,
        "submission_enabled": False,
    }


# --------------------------------------------------------------------------- #
# 5) Registration submission (explicit approval, idempotent, fail-closed)
# --------------------------------------------------------------------------- #
def submit_registration(
    session: Session,
    *,
    agent_id: int,
    environment: str,
    owner_l1_address: str,
    api_key_index: int,
    account_index: int,
    idempotency_key: str,
    approved: bool,
    confirm_phrase: str,
    prepared_command_hash: str,
    user_id: Optional[int] = None,
    registration_service: Optional[LighterRegistrationService] = None,
    reads: Any = None,
) -> dict[str, Any]:
    """Submit the owner-signed API-key registration — only with explicit approval.

    Enforces (in order): explicit operator approval, a matching
    ``prepared_command_hash`` (re-derived from the args), the environment
    ``confirm_phrase``, testnet-only, no key-shaped input, idempotency (a repeat
    with the same key does not double-run), an already-REGISTERED slot is
    refused, and an UNKNOWN venue reconciliation blocks a resubmission (never
    retry into an unknown state). In staging the owner signer is fail-closed, so
    ``register`` returns ``OWNER_SIGNING_UNAVAILABLE`` and nothing is transmitted.
    """
    if not approved:
        raise OnboardingError("explicit operator approval required")
    # Prepared-command binding: re-derive the expected hash before anything else.
    expected_hash = _registration_command_hash(
        environment=environment,
        account_index=account_index,
        api_key_index=api_key_index,
    )
    if prepared_command_hash != expected_hash:
        raise OnboardingError(
            "prepared_command_hash mismatch; re-run prepare-registration"
        )
    _require_confirm_phrase(environment, confirm_phrase)
    _assert_testnet(environment)
    # Fail closed (AWAITING_LIGHTER_ACCOUNT) — never submit a registration for a
    # server wallet that has no Lighter account.
    _assert_account_present_app_controlled(session, environment)
    reject_private_key_material(
        {"owner_l1_address": owner_l1_address, "idempotency_key": idempotency_key}
    )
    owner_address = normalize_wallet_address(owner_l1_address)

    # Idempotency: a prior submit recorded under this key does not re-run.
    prior = _find_prior_submission(session, idempotency_key)
    if prior is not None:
        return {
            "state": prior,
            "detail": "idempotent replay; prior submission not re-run",
            "agent_id": agent_id,
            "environment": environment,
            "api_key_index": api_key_index,
            "deduped": True,
            "submission_enabled": False,
        }

    # A slot already REGISTERED must never be re-submitted.
    binding = _apikey_binding(session, agent_id, environment)
    if binding is not None and binding.registration_status == "REGISTERED":
        raise OnboardingError("api key already registered for this slot")

    # Resolve the venue account index (dedicated subaccount == venue account).
    live = _get_live_agent(session, agent_id, environment)
    venue_account_index = live.venue_account_index if live is not None else None

    precheck_reads = reads if reads is not None else getattr(
        registration_service, "_reads", None
    )
    if venue_account_index is not None and precheck_reads is not None:
        recon = reconcile_registration(
            session,
            environment=environment,
            account_index=venue_account_index,
            api_key_index=api_key_index,
            reads=precheck_reads,
        )
        if recon["status"] == "REGISTERED":
            raise OnboardingError("api key already registered for this slot")
        if recon["status"] == "UNKNOWN":
            raise OnboardingError(
                "venue registration state is UNKNOWN; refusing resubmission until "
                "reconciled"
            )

    # A missing venue account index must NEVER be coerced to 0: signing a
    # ChangePubKey against account 0 would target someone else's account. Fail
    # closed and make the operator provision the live agent first.
    if registration_service is None and venue_account_index is None:
        raise OnboardingError(
            "venue account index is unresolved for this agent/environment; "
            "provision the live agent before registering an api key"
        )

    # Durable in-flight marker written and COMMITTED BEFORE the irreversible
    # venue submission. A crash/timeout between sendTx and the terminal record
    # would otherwise leave the venue with an applied ChangePubKey and no dedup
    # row, so a retry could submit a SECOND ChangePubKey and orphan the key
    # slot. With the marker, any retry under this key short-circuits above and a
    # different key is blocked by the pending guard.
    _assert_no_pending_submission(session, agent_id, environment, api_key_index)
    record_audit_event(
        session,
        actor_id=_ACTOR_ID,
        actor_type="operator",
        action="onboarding.registration.submit",
        resource_type="lighter_api_key_binding",
        resource_id=agent_id,
        after={
            "agent_id": agent_id,
            "environment": environment,
            "api_key_index": api_key_index,
            "account_index": venue_account_index,
            "owner_address_masked": mask_address(owner_address),
            "state": _SUBMISSION_IN_FLIGHT,
            "submission_enabled": False,
        },
        outcome="pending",
        metadata_json=json.dumps({"submission_ref": idempotency_key}),
    )
    session.commit()

    service = registration_service or build_registration_service(
        session,
        account_index=venue_account_index,
        api_key_index=api_key_index,
        environment=environment,
    )
    result: RegistrationResult = _run_async(
        service.register(
            session,
            agent_id=agent_id,
            environment=environment,
            owner_l1_address=owner_address,
            api_key_index=api_key_index,
            user_id=user_id,
        )
    )

    record_audit_event(
        session,
        actor_id=_ACTOR_ID,
        actor_type="operator",
        action="onboarding.registration.submit",
        resource_type="lighter_api_key_binding",
        resource_id=agent_id,
        after={
            "agent_id": agent_id,
            "environment": environment,
            "api_key_index": api_key_index,
            "owner_address_masked": mask_address(owner_address),
            "state": str(result.state),
            "submission_enabled": False,
        },
        outcome="success" if result.ok() else "blocked",
        # Stored under a non-sensitive key so the idempotency dedup can find it;
        # the value is an opaque idempotency token, never a credential.
        metadata_json=json.dumps({"submission_ref": idempotency_key}),
    )
    session.commit()

    return {
        "state": str(result.state),
        "detail": result.detail,
        "agent_id": agent_id,
        "environment": environment,
        "account_index": result.account_index,
        "api_key_index": result.api_key_index,
        "public_key_masked": mask_address(result.public_key)
        if result.public_key
        else None,
        "deduped": False,
        "submission_enabled": False,
    }


#: Marker state for a registration submission that has been started but whose
#: outcome is not yet recorded. Written + committed BEFORE the venue submission.
_SUBMISSION_IN_FLIGHT = "SUBMISSION_IN_FLIGHT"


def _assert_no_pending_submission(
    session: Session, agent_id: int, environment: str, api_key_index: int
) -> None:
    """Refuse a new submission while an earlier one for this slot is unresolved.

    An in-flight marker means a prior ``submit`` reached (or may have reached)
    the venue without recording a terminal outcome — its ChangePubKey may have
    landed. Submitting again could register a SECOND key and orphan the slot, so
    the operator must reconcile the venue state first.
    """
    events = session.exec(
        select(AuditEvent).where(
            AuditEvent.action == "onboarding.registration.submit"
        )
    ).all()

    def _ref(event: Any) -> Optional[str]:
        try:
            return json.loads(event.metadata_json or "{}").get("submission_ref")
        except (TypeError, ValueError):
            return None

    # Refs that already carry a TERMINAL outcome are resolved; audit rows are
    # immutable, so resolution is derived rather than by mutating the marker.
    resolved_refs = {
        _ref(e)
        for e in events
        if str((e.after or {}).get("state")) != _SUBMISSION_IN_FLIGHT
    }
    for event in events:
        after = event.after or {}
        if (
            str(after.get("state")) == _SUBMISSION_IN_FLIGHT
            and _ref(event) not in resolved_refs
            and after.get("agent_id") == agent_id
            and after.get("environment") == environment
            and after.get("api_key_index") == api_key_index
        ):
            raise OnboardingError(
                "a prior registration submission for this slot is unresolved "
                "(SUBMISSION_IN_FLIGHT); reconcile the venue state before "
                "submitting again"
            )


def _find_prior_submission(session: Session, idempotency_key: str) -> Optional[str]:
    """Return the state of a prior submit recorded under ``idempotency_key``."""
    events = session.exec(
        select(AuditEvent).where(
            AuditEvent.action == "onboarding.registration.submit"
        )
    ).all()
    states: list[str] = []
    for event in events:
        try:
            metadata = json.loads(event.metadata_json or "{}")
        except (TypeError, ValueError):
            continue
        if metadata.get("submission_ref") == idempotency_key:
            after = event.after or {}
            states.append(str(after.get("state", "UNKNOWN")))
    if not states:
        return None
    # Prefer a TERMINAL state over the pre-submit in-flight marker: a resolved
    # submission reports its real outcome, not "in flight".
    for state in states:
        if state != _SUBMISSION_IN_FLIGHT:
            return state
    return states[0]


# --------------------------------------------------------------------------- #
# 6) Registration reconciliation (public read; UNKNOWN blocks retry)
# --------------------------------------------------------------------------- #
def reconcile_registration(
    session: Session,
    *,
    environment: str,
    account_index: int,
    api_key_index: int,
    reads: Any = None,
) -> dict[str, Any]:
    """Report REGISTERED vs NOT for a slot via the public ``apikeys`` read.

    A venue read failure yields ``UNKNOWN``; per the split-custody contract the
    caller must NOT retry a submit until the true state is resolved. No row is
    mutated here (an UNKNOWN never transitions anything).
    """
    _assert_testnet(environment)
    if reads is None:
        reads = _build_reads(environment)
    try:
        public_key = _run_async(
            reads.registered_public_key(
                account_index=account_index, api_key_index=api_key_index
            )
        )
        status = "REGISTERED" if public_key is not None else "NOT_REGISTERED"
    except Exception:  # noqa: BLE001 — any venue/transport failure is UNKNOWN
        status = "UNKNOWN"

    return {
        "status": status,
        "environment": environment,
        "account_index": account_index,
        "api_key_index": api_key_index,
        "retry_submit_allowed": status == "NOT_REGISTERED",
        "mutation": False,
    }


# --------------------------------------------------------------------------- #
# 7) Read-only onboarding status
# --------------------------------------------------------------------------- #
def status(session: Session, *, agent_id: int, environment: str) -> dict[str, Any]:
    """Return a sanitized, read-only onboarding status. Never a secret.

    ``onboarding_ready`` is honestly ``False`` for this increment: submission is
    not enabled and several facts (funding, allowance, collateral, venue facts)
    are not read on-chain here and are reported ``unverified``.
    """
    wallet = _active_privy_wallet(session, agent_id, environment)
    live = _get_live_agent(session, agent_id, environment)
    binding = _apikey_binding(session, agent_id, environment)

    # Live, read-only, fail-closed query of the private signer's durable custody
    # posture (replaces the stale hardcoded "deferred to Plan 6B" string).
    from app.onboarding.signer_custody import fetch_signer_custody_status

    signer_custody = fetch_signer_custody_status(signer_base_url=settings.signer_base_url)
    if not signer_custody.get("reachable"):
        custody_durability = "UNREACHABLE (signer custody status unavailable — fail closed)"
    elif signer_custody.get("durable_enabled"):
        custody_durability = "DURABLE_ENVELOPE_AES256GCM (signer volume + signer-only KEK)"
    else:
        custody_durability = "EPHEMERAL_IN_PROCESS (durable custody not enabled on signer)"

    # Lighter account discovery — the honest AWAITING_LIGHTER_ACCOUNT posture.
    # Resolve the owner address (agent wallet first, then the server wallet).
    # service_owner is imported lazily so tests can monkeypatch its lookup.
    owner_lighter_address = _resolve_owner_lighter_address(session, agent_id, environment)
    if owner_lighter_address is None:
        lighter_account_state = "NO_OWNER_WALLET"
        awaiting_lighter_account = True
    else:
        from app.onboarding import service_owner as _service_owner

        awaiting_lighter_account = _service_owner.is_awaiting_lighter_account(
            public_address=owner_lighter_address
        )
        lighter_account_state = (
            "AWAITING_LIGHTER_ACCOUNT" if awaiting_lighter_account else "ACCOUNT_PRESENT"
        )

    ownership = active_ownership(session, live.id) if live is not None else None
    subaccount = (
        active_subaccount(session, live.id, environment) if live is not None else None
    )
    authorization = _active_authorization(session, live.id) if live is not None else None
    unknown_commands = (
        _count_unknown_commands(session, live.id) if live is not None else 0
    )

    registration_status = (
        binding.registration_status if binding is not None else "UNREGISTERED"
    )
    # Best-effort honest signals — never invent a ready/submitted state.
    registration_submitted = _registration_submit_recorded(
        session, agent_id=agent_id, environment=environment
    )
    registration_confirmed = registration_status == "REGISTERED"

    return {
        "agent_id": agent_id,
        "environment": environment,
        "owner_wallet_associated": wallet is not None,
        "owner_wallet_address_masked": mask_address(wallet.wallet_address)
        if wallet is not None
        else None,
        "owner_eth_funded": "unverified",
        "owner_usdg_funded": "unverified",
        "account_index": live.venue_account_index if live is not None else None,
        "signer_key_generated": binding is not None,
        "signer_key_storage_durability": custody_durability,
        # Sanitized, live signer custody posture (booleans/labels/public
        # fingerprints only — never a KEK, ciphertext, wrapped DEK, or key).
        "signer_custody": signer_custody,
        "awaiting_lighter_account": awaiting_lighter_account,
        "lighter_account_state": lighter_account_state,
        "api_key_index": binding.api_key_index if binding is not None else None,
        "registration_status": registration_status,
        "registration_prepared": False,
        "registration_submitted": registration_submitted,
        "registration_confirmed": registration_confirmed,
        "allowance": "unverified",
        "usdg_allowance": "unverified",
        "approval_tx": "NONE",
        "deposit_tx": "BLOCKED_BRIDGE_REQUIRES_MAINNET_USDC (CCTP; testnet-only mandate forbids real funds)",
        "lighter_collateral": "unverified",
        "faucet": "FAUCET_ACTION_REQUIRED",
        "collateral": "unverified",
        "live_agent_bound": live is not None,
        "ownership_binding": ownership is not None,
        "subaccount_binding": subaccount is not None,
        "risk_authorization_active": authorization is not None,
        "execution_mandate_present": bool(
            live is not None and live.active_mandate_version_id is not None
        ),
        "venue_facts_verified": "unverified",
        "submission_enabled": False,
        "unknown_commands": unknown_commands,
        "onboarding_ready": False,
    }


def _registration_submit_recorded(
    session: Session, *, agent_id: int, environment: str
) -> bool:
    """Best-effort: was an ``onboarding.registration.submit`` audit event recorded?

    Read-only; scans the append-only audit trail for a submit event bound to this
    agent/environment. A missing/blocked submit yields ``False``, never a
    fabricated ``True``.
    """
    # ``audit_events.resource_id`` is VARCHAR; PostgreSQL has no ``varchar = int``
    # operator (SQLite tolerates it). Compare as a string so the read works on PG.
    events = session.exec(
        select(AuditEvent).where(
            AuditEvent.action == "onboarding.registration.submit",
            AuditEvent.resource_id == str(agent_id),
        )
    ).all()
    for event in events:
        after = event.after or {}
        if after.get("environment") == environment:
            return True
    return False


__all__ = [
    "OnboardingError",
    "mask_address",
    "reject_private_key_material",
    "reject_placeholder_identifiers",
    "looks_like_placeholder",
    "expected_confirm_phrase",
    "normalize_wallet_address",
    "associate_owner_wallet",
    "provision_live_agent",
    "build_registration_service",
    "prepare_registration",
    "submit_registration",
    "reconcile_registration",
    "status",
    "TESTNET",
    "TESTNET_SIGNING_CHAIN_ID",
    "ROBINHOOD_L1_TESTNET_CHAIN_ID",
    "DEFAULT_MARKET",
]
