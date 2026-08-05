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
from datetime import datetime, timezone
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
)
from app.signer.lighter_registration_adapters import (
    HttpRegistrationReadAdapter,
    SignerKeygenAdapter,
    SignerSubmitAdapter,
)
from app.signer.registration_http_backends import (
    DisabledRegistrationSubmitBackend,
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


def _assert_testnet(environment: str) -> None:
    if environment != TESTNET:
        raise OnboardingError(
            f"onboarding is testnet-only; refused environment {environment!r} "
            "(mainnet is blocked)"
        )
    # Cross-check the pinned signing-domain chain id so a testnet label can never
    # resolve to an unexpected chain.
    if endpoint_profile(environment).chain_id != TESTNET_SIGNING_CHAIN_ID:
        raise OnboardingError("refusing non-testnet signing-domain chain id")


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
) -> dict[str, Any]:
    """Record the ACTIVE agent↔Privy owner-wallet binding (testnet-only, idempotent).

    Refuses mainnet and any key/seed-shaped input. Idempotent: an existing ACTIVE
    binding for the same (agent, environment) with the same wallet is returned
    unchanged; a *different* active wallet is a conflicting-ownership error.
    """
    _assert_testnet(environment)
    reject_private_key_material(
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
    client = LighterReadClient(base_url=profile.api_url, http=httpx.AsyncClient())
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
    _assert_testnet(environment)
    if reads is None:
        reads = _build_reads(environment)
    if keygen is None:
        keygen = _build_keygen(account_index=account_index, api_key_index=api_key_index)
    if owner_signer is None:
        owner_signer = FailClosedOwnerSigner()
    if submitter is None:
        submitter = SignerSubmitAdapter(backend=DisabledRegistrationSubmitBackend())
    return LighterRegistrationService(
        reads=reads,
        keygen=keygen,
        owner_signer=owner_signer,
        submitter=submitter,
    )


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
    would do.
    """
    _assert_testnet(environment)
    return {
        "network": "lighter-robinhood-testnet",
        "chain_id": TESTNET_SIGNING_CHAIN_ID,
        "l1_chain_id": ROBINHOOD_L1_TESTNET_CHAIN_ID,
        "action": "change_pub_key",
        "destination": "purp-lighter-signer",
        "account_index": account_index,
        "api_key_index": api_key_index,
        "estimated_gas": "operator-signed (Privy) — n/a here",
        "expected_state_change": "register api_key_index for account",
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
    idempotency_key: str,
    approved: bool,
    user_id: Optional[int] = None,
    registration_service: Optional[LighterRegistrationService] = None,
    reads: Any = None,
) -> dict[str, Any]:
    """Submit the owner-signed API-key registration — only with explicit approval.

    Enforces (in order): explicit operator approval, testnet-only, no key-shaped
    input, idempotency (a repeat with the same key does not double-run), an
    already-REGISTERED slot is refused, and an UNKNOWN venue reconciliation
    blocks a resubmission (never retry into an unknown state). In staging the
    owner signer is fail-closed, so ``register`` returns
    ``OWNER_SIGNING_UNAVAILABLE`` and nothing is transmitted.
    """
    if not approved:
        raise OnboardingError("explicit operator approval required")
    _assert_testnet(environment)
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
    account_index = live.venue_account_index if live is not None else None

    precheck_reads = reads if reads is not None else getattr(
        registration_service, "_reads", None
    )
    if account_index is not None and precheck_reads is not None:
        recon = reconcile_registration(
            session,
            environment=environment,
            account_index=account_index,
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

    service = registration_service or build_registration_service(
        session,
        account_index=account_index or 0,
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


def _find_prior_submission(session: Session, idempotency_key: str) -> Optional[str]:
    """Return the state of a prior submit recorded under ``idempotency_key``."""
    events = session.exec(
        select(AuditEvent).where(
            AuditEvent.action == "onboarding.registration.submit"
        )
    ).all()
    for event in events:
        try:
            metadata = json.loads(event.metadata_json or "{}")
        except (TypeError, ValueError):
            continue
        if metadata.get("submission_ref") == idempotency_key:
            after = event.after or {}
            return str(after.get("state", "UNKNOWN"))
    return None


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

    ownership = active_ownership(session, live.id) if live is not None else None
    subaccount = (
        active_subaccount(session, live.id, environment) if live is not None else None
    )
    authorization = _active_authorization(session, live.id) if live is not None else None
    unknown_commands = (
        _count_unknown_commands(session, live.id) if live is not None else 0
    )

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
        "api_key_index": binding.api_key_index if binding is not None else None,
        "registration_status": binding.registration_status
        if binding is not None
        else "UNREGISTERED",
        "allowance": "unverified",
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


__all__ = [
    "OnboardingError",
    "mask_address",
    "reject_private_key_material",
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
