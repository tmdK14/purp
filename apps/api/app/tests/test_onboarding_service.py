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
# Realistic long opaque Privy identifiers (short/placeholder tokens are refused).
_PRIVY_WALLET = "clwallet0a1b2c3d4e5f6g7h8"
_PRIVY_USER = "cluser0a1b2c3d4e5f6g7h8i9"


def _confirm(environment: str = "testnet") -> str:
    """The exact environment confirmation phrase a mutating call must present."""
    return service.expected_confirm_phrase(environment)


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


@pytest.fixture(autouse=True)
def _stub_signer_custody(monkeypatch):
    """Default: no network in unit tests — the live signer-custody query is stubbed
    to a fail-closed ``unreachable``. Tests that need a specific posture override
    this via their own ``monkeypatch.setattr`` (applied after this fixture)."""
    monkeypatch.setattr(
        "app.onboarding.signer_custody.fetch_signer_custody_status",
        lambda *, signer_base_url, **_: {
            "reachable": False, "custody_health": "unreachable", "durable_enabled": None,
            "volume_present": None, "kek_present": None, "encrypted_key_present": None,
            "format_version": None, "storage_backend": None, "kek_id": None,
            "key_fingerprints": [],
        },
    )
    # No network for the Lighter account lookup in unit tests (default: awaiting).
    monkeypatch.setattr(
        "app.onboarding.service_owner.is_awaiting_lighter_account",
        lambda *, public_address, **_: True,
    )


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
    params.setdefault("confirm_phrase", _confirm(params["environment"]))
    return service.provision_live_agent(session, **params)


def _submit(
    session: Session,
    *,
    agent_id: int,
    idempotency_key: str,
    account_index: int = 5,
    api_key_index: int = 3,
    environment: str = "testnet",
    approved: bool = True,
    owner_l1_address: str = _WALLET,
    confirm_phrase: Optional[str] = None,
    prepared_command_hash: Optional[str] = None,
    **kwargs,
) -> dict:
    """Submit with the prepared-command hash derived from a matching prepare."""
    if prepared_command_hash is None:
        prep = service.prepare_registration(
            session,
            agent_id=agent_id,
            environment=environment,
            account_index=account_index,
            api_key_index=api_key_index,
        )
        prepared_command_hash = prep["prepared_command_hash"]
    if confirm_phrase is None:
        confirm_phrase = _confirm(environment)
    return service.submit_registration(
        session,
        agent_id=agent_id,
        environment=environment,
        owner_l1_address=owner_l1_address,
        api_key_index=api_key_index,
        account_index=account_index,
        idempotency_key=idempotency_key,
        approved=approved,
        confirm_phrase=confirm_phrase,
        prepared_command_hash=prepared_command_hash,
        **kwargs,
    )


# --------------------------------------------------------------------------- #
# 1) Owner wallet association
# --------------------------------------------------------------------------- #
def test_associate_owner_wallet_succeeds_and_is_idempotent(session):
    first = service.associate_owner_wallet(
        session,
        agent_id=1,
        user_id=7,
        wallet_address=_WALLET,
        privy_wallet_id=_PRIVY_WALLET,
        privy_user_id=_PRIVY_USER,
        environment="testnet",
        confirm_phrase=_confirm(),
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
        privy_wallet_id=_PRIVY_WALLET,
        privy_user_id=_PRIVY_USER,
        environment="testnet",
        confirm_phrase=_confirm(),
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
        privy_wallet_id=_PRIVY_WALLET, privy_user_id=_PRIVY_USER,
        environment="testnet", confirm_phrase=_confirm(),
    )
    with pytest.raises(OnboardingError):
        service.associate_owner_wallet(
            session, agent_id=1, user_id=7,
            # A different, valid, non-placeholder wallet → conflicting ownership.
            wallet_address="0xAbC0000000000000000000000000000000000999",
            privy_wallet_id=_PRIVY_WALLET + "b", privy_user_id=_PRIVY_USER + "b",
            environment="testnet", confirm_phrase=_confirm(),
        )


def test_mainnet_association_rejected(session):
    with pytest.raises(OnboardingError):
        service.associate_owner_wallet(
            session, agent_id=1, user_id=7, wallet_address=_WALLET,
            privy_wallet_id=_PRIVY_WALLET, privy_user_id=_PRIVY_USER,
            environment="mainnet", confirm_phrase=_confirm("mainnet"),
        )


def test_private_key_input_rejected(session):
    seed = "0x" + "a" * 64  # 32-byte private-key-shaped hex
    with pytest.raises(OnboardingError):
        service.associate_owner_wallet(
            session, agent_id=1, user_id=7, wallet_address=_WALLET,
            privy_wallet_id=seed, privy_user_id=_PRIVY_USER,
            environment="testnet", confirm_phrase=_confirm(),
        )
    mnemonic = " ".join(["abandon"] * 12)
    with pytest.raises(OnboardingError):
        service.associate_owner_wallet(
            session, agent_id=1, user_id=7, wallet_address=_WALLET,
            privy_wallet_id=_PRIVY_WALLET, privy_user_id=mnemonic,
            environment="testnet", confirm_phrase=_confirm(),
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
def test_prepare_registration_is_sanitized_and_non_mutating(session, monkeypatch):
    monkeypatch.setattr(
        "app.onboarding.signer_custody.fetch_signer_custody_status",
        lambda *, signer_base_url, **_: {"reachable": True, "key_fingerprints": []},
    )
    before = len(session.exec(select(AuditEvent)).all())
    preview = service.prepare_registration(
        session, agent_id=1, environment="testnet", account_index=5, api_key_index=3,
    )
    assert preview["network"] == "lighter-robinhood-testnet"
    assert preview["chain_id"] == 300
    assert preview["signing_domain"] == 300
    assert preview["l1_chain_id"] == 46630
    assert preview["action"] == "change_pub_key"
    assert preview["mutation"] is False
    assert preview["submission_enabled"] is False
    # §8 preview fields.
    assert preview["environment"] == "testnet"
    assert preview["api_endpoint"] == "https://api.rh-testnet.lighter.xyz"
    assert preview["reconciliation_endpoint"] == "/apikeys"
    assert preview["message_hash"] == "UNRESOLVED_REQUIRES_GENERATED_PUBLIC_KEY"
    assert "expiry_utc" in preview
    assert preview["signing_adapter_available"] is False  # no Privy server wallet configured
    # A stable, deterministic prepared-command hash is returned.
    assert isinstance(preview["prepared_command_hash"], str)
    assert len(preview["prepared_command_hash"]) == 64
    # Sanitized: no owner private key / seed / secret ever appears.
    dumped = json.dumps(preview)
    for forbidden in ("private", "seed", "mnemonic", "secret"):
        assert forbidden not in dumped.lower()
    again = service.prepare_registration(
        session, agent_id=1, environment="testnet", account_index=5, api_key_index=3,
    )
    assert again["prepared_command_hash"] == preview["prepared_command_hash"]
    # No mutation: no audit row, no binding.
    assert len(session.exec(select(AuditEvent)).all()) == before


def test_submit_registration_requires_approval(session):
    with pytest.raises(OnboardingError):
        _submit(session, agent_id=1, idempotency_key="idem-1", approved=False)


def test_submit_with_wrong_prepared_hash_refused(session):
    svc = _fail_closed_service(pubkey=None)
    with pytest.raises(OnboardingError):
        _submit(
            session, agent_id=1, idempotency_key="idem-badhash",
            prepared_command_hash="0" * 64, registration_service=svc,
        )


def test_submit_with_wrong_confirm_phrase_refused(session):
    svc = _fail_closed_service(pubkey=None)
    with pytest.raises(OnboardingError):
        _submit(
            session, agent_id=1, idempotency_key="idem-badphrase",
            confirm_phrase="CONFIRM-WRONG-WRONG", registration_service=svc,
        )


def test_submit_in_staging_yields_owner_signing_unavailable(session):
    svc = _fail_closed_service(pubkey=None)
    result = _submit(
        session, agent_id=1, idempotency_key="idem-1", registration_service=svc,
    )
    assert result["state"] == RegistrationState.OWNER_SIGNING_UNAVAILABLE.value
    assert result["submission_enabled"] is False


def test_submit_is_idempotent_on_repeat_key(session):
    svc = _fail_closed_service(pubkey=None)
    first = _submit(
        session, agent_id=1, idempotency_key="idem-42", registration_service=svc,
    )
    assert first["deduped"] is False
    second = _submit(
        session, agent_id=1, idempotency_key="idem-42", registration_service=svc,
    )
    assert second["deduped"] is True


def test_unknown_reconcile_blocks_submit_retry(session):
    _provision(session)  # gives the live agent a venue_account_index to reconcile
    svc = _fail_closed_service(raise_on_verify=True)
    with pytest.raises(OnboardingError):
        _submit(
            session, agent_id=101, idempotency_key="idem-unknown",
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
def _patch_signer_custody(monkeypatch, view):
    """Deterministically stub the live signer custody query (no network)."""
    monkeypatch.setattr(
        "app.onboarding.signer_custody.fetch_signer_custody_status",
        lambda *, signer_base_url, **_: dict(view),
    )


_DURABLE_CUSTODY = {
    "reachable": True,
    "custody_health": "healthy",
    "durable_enabled": True,
    "volume_present": True,
    "kek_present": True,
    "encrypted_key_present": False,
    "format_version": 1,
    "storage_backend": "railway-volume-aesgcm-envelope/v1",
    "kek_id": "deadbeef0000",
    "key_fingerprints": [],
}


def test_status_reports_onboarding_not_ready(session, monkeypatch):
    _patch_signer_custody(monkeypatch, _DURABLE_CUSTODY)
    _provision(session)
    service.associate_owner_wallet(
        session, agent_id=101, user_id=7, wallet_address=_WALLET,
        privy_wallet_id=_PRIVY_WALLET, privy_user_id=_PRIVY_USER,
        environment="testnet", confirm_phrase=_confirm(),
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
    # §2: status now reflects the LIVE signer custody posture (durable).
    assert snapshot["signer_key_storage_durability"].startswith("DURABLE_ENVELOPE")
    assert snapshot["signer_custody"]["durable_enabled"] is True
    assert snapshot["signer_custody"]["reachable"] is True
    assert snapshot["registration_prepared"] is False
    assert snapshot["registration_confirmed"] is False
    assert snapshot["usdg_allowance"] == "unverified"
    assert snapshot["approval_tx"] == "NONE"
    # §3: bridge-aware deposit posture — never the obsolete direct-contract selector.
    assert "SELECTOR" not in snapshot["deposit_tx"]
    assert "MAINNET_USDC" in snapshot["deposit_tx"]
    assert snapshot["lighter_collateral"] == "unverified"
    assert snapshot["faucet"] == "FAUCET_ACTION_REQUIRED"


def test_status_reads_real_signer_custody(session, monkeypatch):
    """§9(3): onboarding status passes through the live signer custody block."""
    _patch_signer_custody(monkeypatch, _DURABLE_CUSTODY)
    _provision(session)
    snapshot = service.status(session, agent_id=101, environment="testnet")
    sc = snapshot["signer_custody"]
    assert sc["volume_present"] is True and sc["kek_present"] is True
    assert sc["storage_backend"] == "railway-volume-aesgcm-envelope/v1"
    # No secret material is ever surfaced.
    dumped = json.dumps(snapshot)
    for forbidden in ("wrapped_dek", "secret", "private", "ciphertext"):
        assert forbidden not in dumped


def test_status_fails_closed_when_signer_custody_unreachable(session, monkeypatch):
    """§9(4): an unreachable signer custody makes status report a fail-closed posture."""
    unreachable = {
        "reachable": False, "custody_health": "unreachable", "durable_enabled": None,
        "volume_present": None, "kek_present": None, "encrypted_key_present": None,
        "format_version": None, "storage_backend": None, "kek_id": None,
        "key_fingerprints": [],
    }
    _patch_signer_custody(monkeypatch, unreachable)
    _provision(session)
    snapshot = service.status(session, agent_id=101, environment="testnet")
    assert snapshot["signer_custody"]["reachable"] is False
    assert snapshot["signer_key_storage_durability"].startswith("UNREACHABLE")
    assert snapshot["onboarding_ready"] is False


def test_no_key_material_in_outputs_or_audit(session):
    _provision(session)
    service.associate_owner_wallet(
        session, agent_id=101, user_id=7, wallet_address=_WALLET,
        privy_wallet_id=_PRIVY_WALLET, privy_user_id=_PRIVY_USER,
        environment="testnet", confirm_phrase=_confirm(),
    )
    svc = _fail_closed_service(pubkey=None)
    _submit(
        session, agent_id=101, idempotency_key="idem-1",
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


# --------------------------------------------------------------------------- #
# 8) Mutation-safety hardening: placeholder + confirm-phrase + prepared hash
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize(
    "bad_wallet",
    [
        "0x0000000000000000000000000000000000000000",  # zero address
        "0x1111111111111111111111111111111111111111",  # all-same-nibble
        "0xffffffffffffffffffffffffffffffffffffffff",  # all-same-nibble (f)
        "0x000000000000000000000000000000000000dEaD",  # burn suffix
        "0xdeAD000000000000000000000000000000000000",  # burn prefix
        "0x123",  # wrong shape
        "not-an-address",  # wrong shape
    ],
)
def test_placeholder_wallet_rejected_creates_no_row(session, bad_wallet):
    with pytest.raises(OnboardingError):
        service.associate_owner_wallet(
            session, agent_id=1, user_id=7, wallet_address=bad_wallet,
            privy_wallet_id=_PRIVY_WALLET, privy_user_id=_PRIVY_USER,
            environment="testnet", confirm_phrase=_confirm(),
        )
    # Regression: placeholder data can never create a staging row.
    assert session.exec(select(AgentPrivyWallet)).all() == []


@pytest.mark.parametrize(
    "bad_id",
    ["", "test", "placeholder", "dummy", "pw1", "changeme", "null", "short", "a b c d"],
)
def test_placeholder_privy_id_rejected_creates_no_row(session, bad_id):
    with pytest.raises(OnboardingError):
        service.associate_owner_wallet(
            session, agent_id=1, user_id=7, wallet_address=_WALLET,
            privy_wallet_id=bad_id, privy_user_id=_PRIVY_USER,
            environment="testnet", confirm_phrase=_confirm(),
        )
    assert session.exec(select(AgentPrivyWallet)).all() == []


def test_seed_shaped_input_rejected_in_every_field(session):
    seed = "0x" + "a" * 64
    for field in ("wallet_address", "privy_wallet_id", "privy_user_id"):
        kwargs = dict(
            agent_id=1, user_id=7, wallet_address=_WALLET,
            privy_wallet_id=_PRIVY_WALLET, privy_user_id=_PRIVY_USER,
            environment="testnet", confirm_phrase=_confirm(),
        )
        kwargs[field] = seed
        with pytest.raises(OnboardingError):
            service.associate_owner_wallet(session, **kwargs)
    assert session.exec(select(AgentPrivyWallet)).all() == []


def test_missing_or_wrong_confirm_phrase_creates_no_row(session):
    for phrase in ("", "CONFIRM-WRONG-WRONG", _confirm() + "x"):
        with pytest.raises(OnboardingError):
            service.associate_owner_wallet(
                session, agent_id=1, user_id=7, wallet_address=_WALLET,
                privy_wallet_id=_PRIVY_WALLET, privy_user_id=_PRIVY_USER,
                environment="testnet", confirm_phrase=phrase,
            )
    assert session.exec(select(AgentPrivyWallet)).all() == []


def test_expected_confirm_phrase_format():
    # Exact format: CONFIRM-{ENVIRONMENT}-{DEPLOYMENT}, both upper-cased.
    from app.config import settings

    assert service.expected_confirm_phrase("testnet") == (
        f"CONFIRM-TESTNET-{settings.environment.upper()}"
    )


def test_provision_requires_confirm_phrase(session):
    with pytest.raises(OnboardingError):
        _provision(session, confirm_phrase="CONFIRM-WRONG-WRONG")


def test_correct_hash_and_phrase_yields_owner_signing_unavailable(session):
    svc = _fail_closed_service(pubkey=None)
    result = _submit(
        session, agent_id=7, idempotency_key="idem-ok", registration_service=svc,
    )
    assert result["state"] == RegistrationState.OWNER_SIGNING_UNAVAILABLE.value


def test_status_registration_submitted_true_after_submit(session):
    svc = _fail_closed_service(pubkey=None)
    _submit(session, agent_id=55, idempotency_key="idem-sub", registration_service=svc)
    snapshot = service.status(session, agent_id=55, environment="testnet")
    assert snapshot["registration_submitted"] is True
    assert snapshot["registration_confirmed"] is False


# --------------------------------------------------------------------------- #
# Owner-wallet creation (operator-only, gated, no export)
# --------------------------------------------------------------------------- #
class _FakeWallet:
    def __init__(self, wid, addr):
        self.id = wid
        self.address = addr
        self.chain_type = "ethereum"


class _FakePrivyClient:
    def __init__(self, available=True):
        self._available = available
        self.create_calls = 0

    def is_available(self):
        return self._available

    def create_wallet(self, *, chain_type="ethereum"):
        self.create_calls += 1
        return _FakeWallet("wal_test_123", "0xAbC0000000000000000000000000000000000123")


def test_owner_wallet_preview_is_sanitized_and_non_mutating():
    preview = service.owner_wallet_creation_preview(environment="testnet")
    assert preview["chain_type"] == "ethereum"
    assert preview["executable"] is False
    assert preview["mutation"] is False
    assert preview["returns_only_public_material"] is True
    assert preview["generic_signing"] is False
    dumped = json.dumps(preview)
    for forbidden in ("private", "secret", "seed", "mnemonic"):
        assert forbidden not in dumped.lower()


def test_owner_wallet_preview_testnet_only():
    with pytest.raises(OnboardingError):
        service.owner_wallet_creation_preview(environment="mainnet")


def test_create_owner_wallet_requires_approval(session):
    with pytest.raises(OnboardingError):
        service.create_owner_wallet(
            session, environment="testnet", idempotency_key="k1",
            confirm_phrase=_confirm(), approved=False,
            client_factory=lambda: _FakePrivyClient(),
        )


def test_create_owner_wallet_requires_confirm_phrase(session):
    with pytest.raises(OnboardingError):
        service.create_owner_wallet(
            session, environment="testnet", idempotency_key="k1",
            confirm_phrase="WRONG-PHRASE", approved=True,
            client_factory=lambda: _FakePrivyClient(),
        )


def test_create_owner_wallet_rejects_mainnet(session):
    with pytest.raises(OnboardingError):
        service.create_owner_wallet(
            session, environment="mainnet", idempotency_key="k1",
            confirm_phrase=_confirm(), approved=True,
            client_factory=lambda: _FakePrivyClient(),
        )


def test_create_owner_wallet_fails_closed_when_client_unavailable(session):
    with pytest.raises(OnboardingError):
        service.create_owner_wallet(
            session, environment="testnet", idempotency_key="k1",
            confirm_phrase=_confirm(), approved=True,
            client_factory=lambda: _FakePrivyClient(available=False),
        )


def test_create_owner_wallet_creates_and_is_idempotent(session):
    client = _FakePrivyClient()
    res = service.create_owner_wallet(
        session, environment="testnet", idempotency_key="idem-w1",
        confirm_phrase=_confirm(), approved=True, client_factory=lambda: client,
    )
    assert res["mutation"] is True
    assert res["privy_wallet_id"] == "wal_test_123"
    assert res["wallet_address"] == "0xAbC0000000000000000000000000000000000123"
    assert res["returns_only_public_material"] is True
    # No private material of any kind in the output.
    dumped = json.dumps(res)
    for forbidden in ("private", "secret", "seed", "mnemonic"):
        assert forbidden not in dumped.lower()
    assert client.create_calls == 1
    # Idempotent: same key -> deduped replay, NO second wallet created.
    again = service.create_owner_wallet(
        session, environment="testnet", idempotency_key="idem-w1",
        confirm_phrase=_confirm(), approved=True, client_factory=lambda: client,
    )
    assert again["deduped"] is True
    assert again["mutation"] is False
    assert client.create_calls == 1
    # Exactly one sanitized audit event, address masked (no raw address in audit).
    events = session.exec(
        select(AuditEvent).where(AuditEvent.action == "onboarding.owner_wallet.create")
    ).all()
    assert len(events) == 1
