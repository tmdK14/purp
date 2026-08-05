"""Unit tests for the operator onboarding control-plane service (Plan 6A).

These records gate live orders, so the tests pin the security posture as much as
the behaviour: testnet-only, fail-closed, idempotent, no key material in any
returned dict or audit row, submission never enabled. The authz-simulation test
proves the provisioned rows are *correct* by driving the real
``app.v1.live.authz.authorize_agent`` against them and asserting a live order
would authorize.

Standard repo pattern: an in-memory SQLite engine with
``SQLModel.metadata.create_all``. Importing the model packages registers every
referenced table (and the append-only immutability guard).
"""
from __future__ import annotations

import json
from decimal import Decimal
from typing import Optional

import pytest
from sqlalchemy.exc import IntegrityError
from sqlalchemy.pool import StaticPool
from sqlmodel import Session, SQLModel, create_engine, select

# Registering every referenced table + the immutability guard.
import app.models  # noqa: F401
import app.trading.models  # noqa: F401
import app.v1.models  # noqa: F401
from app.models import AuditEvent
from app.onboarding import service
from app.onboarding.service import OnboardingError
from app.signer.lighter_registration import (
    FailClosedOwnerSigner,
    LighterRegistrationService,
    RegistrationState,
    SubmissionUnavailable,
)
from app.trading.models.live_agent import (
    EffectiveRiskAuthorization,
    LiveAgent,
    RiskMandateVersion,
)
from app.v1.live.authz import authorize_agent
from app.v1.models import AgentPrivyWallet

_WALLET = "0xAbC0000000000000000000000000000000000123"


@pytest.fixture()
def session():
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    SQLModel.metadata.create_all(engine)
    with Session(engine) as value:
        yield value


# --------------------------------------------------------------------------- #
# Injected registration-service test doubles
# --------------------------------------------------------------------------- #
class _FakeReads:
    """Public reads double. ``registered_public_key`` behaviour is configurable."""

    def __init__(self, *, account_index: int = 5, pubkey: Optional[str] = None,
                 raise_on_verify: bool = False) -> None:
        self._account_index = account_index
        self._pubkey = pubkey
        self._raise = raise_on_verify

    async def accounts_by_l1_address(self, *, l1_address: str) -> list[int]:
        return [self._account_index]

    async def registered_public_key(self, *, account_index: int, api_key_index: int):
        if self._raise:
            raise RuntimeError("venue read unavailable")
        return self._pubkey


class _FakeKeygen:
    def generate_keypair(self) -> tuple[str, str]:
        return ("pubkey-abc123", "fingerprint-xyz")


def _fail_closed_service(**reads_kwargs) -> LighterRegistrationService:
    return LighterRegistrationService(
        reads=_FakeReads(**reads_kwargs),
        keygen=_FakeKeygen(),
        owner_signer=FailClosedOwnerSigner(),
        submitter=SubmissionUnavailable(),
    )


def _provision(session: Session, **overrides) -> dict:
    params = dict(
        agent_id=101,
        owner_user_id=7,
        account_index=5,
        subaccount_index=5,
        api_key_index=3,
        environment="testnet",
    )
    params.update(overrides)
    return service.provision_live_agent(session, **params)


# --------------------------------------------------------------------------- #
# 1) Owner wallet association
# --------------------------------------------------------------------------- #
def test_associate_owner_wallet_succeeds_and_is_idempotent(session):
    first = service.associate_owner_wallet(
        session,
        agent_id=1,
        user_id=7,
        wallet_address=_WALLET,
        privy_wallet_id="pw-1",
        privy_user_id="pu-1",
        environment="testnet",
    )
    assert first["status"] == "ACTIVE"
    assert first["deduped"] is False
    # Masked, never the full address.
    assert first["wallet_address_masked"] == "0xabc0…0123"
    assert _WALLET not in json.dumps(first)

    again = service.associate_owner_wallet(
        session,
        agent_id=1,
        user_id=7,
        wallet_address=_WALLET.lower(),
        privy_wallet_id="pw-1",
        privy_user_id="pu-1",
        environment="testnet",
    )
    assert again["deduped"] is True

    rows = session.exec(
        select(AgentPrivyWallet).where(AgentPrivyWallet.agent_id == 1)
    ).all()
    assert len(rows) == 1  # no duplicate ACTIVE binding
    assert rows[0].wallet_address == _WALLET.lower()


def test_conflicting_owner_wallet_rejected(session):
    service.associate_owner_wallet(
        session, agent_id=1, user_id=7, wallet_address=_WALLET,
        privy_wallet_id="pw-1", privy_user_id="pu-1", environment="testnet",
    )
    with pytest.raises(OnboardingError):
        service.associate_owner_wallet(
            session, agent_id=1, user_id=7,
            wallet_address="0x1111111111111111111111111111111111111111",
            privy_wallet_id="pw-2", privy_user_id="pu-2", environment="testnet",
        )


def test_mainnet_association_rejected(session):
    with pytest.raises(OnboardingError):
        service.associate_owner_wallet(
            session, agent_id=1, user_id=7, wallet_address=_WALLET,
            privy_wallet_id="pw-1", privy_user_id="pu-1", environment="mainnet",
        )


def test_private_key_input_rejected(session):
    seed = "0x" + "a" * 64  # 32-byte private-key-shaped hex
    with pytest.raises(OnboardingError):
        service.associate_owner_wallet(
            session, agent_id=1, user_id=7, wallet_address=_WALLET,
            privy_wallet_id=seed, privy_user_id="pu-1", environment="testnet",
        )
    mnemonic = " ".join(["abandon"] * 12)
    with pytest.raises(OnboardingError):
        service.associate_owner_wallet(
            session, agent_id=1, user_id=7, wallet_address=_WALLET,
            privy_wallet_id="pw-1", privy_user_id=mnemonic, environment="testnet",
        )


# --------------------------------------------------------------------------- #
# 2) Provision the authorization chain
# --------------------------------------------------------------------------- #
def test_provision_creates_full_chain_and_is_idempotent(session):
    result = _provision(session)
    assert isinstance(result["live_agent_id"], int)
    assert result["ownership_binding"] is True
    assert result["subaccount_binding"] is True
    assert result["risk_authorization_active"] is True
    assert result["execution_mandate_present"] is True
    assert result["submission_enabled"] is False

    live_id = result["live_agent_id"]

    # Idempotent: a second run creates no duplicates.
    result2 = _provision(session)
    assert result2["live_agent_id"] == live_id

    assert len(session.exec(select(LiveAgent)).all()) == 1
    assert len(session.exec(select(RiskMandateVersion)).all()) == 1
    active = session.exec(
        select(EffectiveRiskAuthorization).where(
            EffectiveRiskAuthorization.status == "active"
        )
    ).all()
    assert len(active) == 1


def test_authz_simulation_live_order_would_authorize(session):
    """The provisioned rows are correct: a live order WOULD authorize."""
    result = _provision(session)
    live_id = result["live_agent_id"]

    # Drive the REAL authorization service against the provisioned rows.
    ctx = authorize_agent(
        session,
        live_agent_id=live_id,
        principal_user_id=7,
        environment="testnet",
    )
    assert ctx.owner_user_id == 7
    assert ctx.subaccount_index == 5  # dedicated subaccount == venue account index

    # And the risk gate is satisfied: an ACTIVE authorization + present mandate.
    live = session.get(LiveAgent, live_id)
    assert live.active_mandate_version_id is not None
    authorization = session.exec(
        select(EffectiveRiskAuthorization).where(
            EffectiveRiskAuthorization.live_agent_id == live_id,
            EffectiveRiskAuthorization.status == "active",
        )
    ).first()
    assert authorization is not None
    assert authorization.mandate_version_id == live.active_mandate_version_id
    # All three preconditions for a live order to authorize are present.


def test_duplicate_live_agent_rejected(session):
    _provision(session)
    # A second LiveAgent for the same V1 agent violates uq_live_agent_agent_id.
    session.add(LiveAgent(agent_id=101, environment="testnet"))
    with pytest.raises(IntegrityError):
        session.commit()
    session.rollback()


def test_risk_authorization_is_testnet_only(session):
    with pytest.raises(OnboardingError):
        _provision(session, environment="mainnet")


def test_mandate_limits_market_quantity_and_notional(session):
    _provision(session)
    mandate = session.exec(select(RiskMandateVersion)).first()
    assert mandate.permitted_markets == ["ETH"]
    assert mandate.max_single_order_notional == Decimal("25")
    assert mandate.max_position_notional_per_market == Decimal("25")
    assert mandate.max_total_deployed_margin == Decimal("25")
    assert mandate.max_leverage == Decimal("1")
    assert mandate.max_open_positions == 1
    assert mandate.recovery_mode == "manual"
    # Exact decimals, never floats.
    assert isinstance(mandate.max_single_order_notional, Decimal)


def test_withdrawal_transfer_not_grantable(session):
    result = _provision(session)
    assert result["withdrawal_transfer_grantable"] is False
    # A mandate can never encode a withdrawal/transfer capability.
    with pytest.raises(OnboardingError):
        _provision(session, agent_id=202, account_index=9, subaccount_index=9,
                   market="withdraw")


# --------------------------------------------------------------------------- #
# 4/5/6) Registration preview / submission / reconciliation
# --------------------------------------------------------------------------- #
def test_prepare_registration_is_sanitized_and_non_mutating(session):
    before = len(session.exec(select(AuditEvent)).all())
    preview = service.prepare_registration(
        session, agent_id=1, environment="testnet", account_index=5, api_key_index=3,
    )
    assert preview["network"] == "lighter-robinhood-testnet"
    assert preview["chain_id"] == 300
    assert preview["l1_chain_id"] == 46630
    assert preview["action"] == "change_pub_key"
    assert preview["mutation"] is False
    assert preview["submission_enabled"] is False
    # No mutation: no audit row, no binding.
    assert len(session.exec(select(AuditEvent)).all()) == before


def test_submit_registration_requires_approval(session):
    with pytest.raises(OnboardingError):
        service.submit_registration(
            session, agent_id=1, environment="testnet", owner_l1_address=_WALLET,
            api_key_index=3, idempotency_key="idem-1", approved=False,
        )


def test_submit_in_staging_yields_owner_signing_unavailable(session):
    svc = _fail_closed_service(pubkey=None)
    result = service.submit_registration(
        session, agent_id=1, environment="testnet", owner_l1_address=_WALLET,
        api_key_index=3, idempotency_key="idem-1", approved=True,
        registration_service=svc,
    )
    assert result["state"] == RegistrationState.OWNER_SIGNING_UNAVAILABLE.value
    assert result["submission_enabled"] is False


def test_submit_is_idempotent_on_repeat_key(session):
    svc = _fail_closed_service(pubkey=None)
    first = service.submit_registration(
        session, agent_id=1, environment="testnet", owner_l1_address=_WALLET,
        api_key_index=3, idempotency_key="idem-42", approved=True,
        registration_service=svc,
    )
    assert first["deduped"] is False
    second = service.submit_registration(
        session, agent_id=1, environment="testnet", owner_l1_address=_WALLET,
        api_key_index=3, idempotency_key="idem-42", approved=True,
        registration_service=svc,
    )
    assert second["deduped"] is True


def test_unknown_reconcile_blocks_submit_retry(session):
    _provision(session)  # gives the live agent a venue_account_index to reconcile
    svc = _fail_closed_service(raise_on_verify=True)
    with pytest.raises(OnboardingError):
        service.submit_registration(
            session, agent_id=101, environment="testnet", owner_l1_address=_WALLET,
            api_key_index=3, idempotency_key="idem-unknown", approved=True,
            registration_service=svc,
        )


def test_reconcile_reports_states(session):
    registered = service.reconcile_registration(
        session, environment="testnet", account_index=5, api_key_index=3,
        reads=_FakeReads(pubkey="pk-live"),
    )
    assert registered["status"] == "REGISTERED"
    assert registered["retry_submit_allowed"] is False

    not_registered = service.reconcile_registration(
        session, environment="testnet", account_index=5, api_key_index=3,
        reads=_FakeReads(pubkey=None),
    )
    assert not_registered["status"] == "NOT_REGISTERED"

    unknown = service.reconcile_registration(
        session, environment="testnet", account_index=5, api_key_index=3,
        reads=_FakeReads(raise_on_verify=True),
    )
    assert unknown["status"] == "UNKNOWN"
    assert unknown["retry_submit_allowed"] is False
    assert unknown["mutation"] is False


# --------------------------------------------------------------------------- #
# 7) Read-only status + no-secret guarantees
# --------------------------------------------------------------------------- #
def test_status_reports_onboarding_not_ready(session):
    _provision(session)
    service.associate_owner_wallet(
        session, agent_id=101, user_id=7, wallet_address=_WALLET,
        privy_wallet_id="pw-1", privy_user_id="pu-1", environment="testnet",
    )
    snapshot = service.status(session, agent_id=101, environment="testnet")
    assert snapshot["onboarding_ready"] is False
    assert snapshot["submission_enabled"] is False
    assert snapshot["live_agent_bound"] is True
    assert snapshot["ownership_binding"] is True
    assert snapshot["subaccount_binding"] is True
    assert snapshot["risk_authorization_active"] is True
    assert snapshot["execution_mandate_present"] is True
    assert snapshot["owner_wallet_associated"] is True
    assert snapshot["unknown_commands"] == 0
    # Honest "unverified" for facts not read on-chain here.
    assert snapshot["allowance"] == "unverified"
    assert snapshot["owner_wallet_address_masked"] == "0xabc0…0123"


def test_no_key_material_in_outputs_or_audit(session):
    _provision(session)
    service.associate_owner_wallet(
        session, agent_id=101, user_id=7, wallet_address=_WALLET,
        privy_wallet_id="pw-1", privy_user_id="pu-1", environment="testnet",
    )
    svc = _fail_closed_service(pubkey=None)
    service.submit_registration(
        session, agent_id=101, environment="testnet", owner_l1_address=_WALLET,
        api_key_index=3, idempotency_key="idem-1", approved=True,
        registration_service=svc, reads=None,
    )
    # The full owner address never appears in any audit row.
    dumped = json.dumps(
        [
            {"before": e.before, "after": e.after, "metadata": e.metadata_json}
            for e in session.exec(select(AuditEvent)).all()
        ]
    )
    assert _WALLET not in dumped
    assert _WALLET.lower() not in dumped
    lowered = dumped.lower()
    for token in ("private", "mnemonic", "privkey", "seed_phrase"):
        assert token not in lowered
