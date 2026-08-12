"""Plan 7 — mainnet API-key REGISTRATION arming (offline, mocked ports / fake settings).

Everything is mocked/injected: no network, no real Privy, no real settings singleton.
Mainnet registration is refused unless the deployment is FULLY armed, and the arming is
deliberately SEPARATE from ``live_submission_enabled`` (the order-execution switch).

Covered:
* mainnet blocked by DEFAULT at the service guard AND the adapter owner-signing guard,
  with sanitized reasons (environment names + arming booleans only);
* each individual arming condition missing → blocked;
* fully-armed fake settings → service guard passes; ChangePubKeyRequest carries
  chain_id 466324; adapter signed_tx carries l1_chain_id 4663 + signing_domain 466324;
* blank mainnet_l1_rpc_url with everything else armed → blocked at the adapter.
"""
from __future__ import annotations

import asyncio
from dataclasses import dataclass

import pytest
from sqlmodel import Session, SQLModel, create_engine, select

from app.signer.lighter_boundary import SignerBoundaryError
from app.signer.lighter_registration import (
    ChangePubKeyRequest,
    LighterRegistrationService,
    RegistrationState,
    mainnet_registration_unmet_reasons,
)
from app.signer.lighter_registration_adapters import PrivyOwnerSigningAdapter
from app.v1.models import LighterApiKeyBinding

PRIVATE_SENTINEL = "0xPRIVATE-SIGNER-ONLY-DO-NOT-LEAK"


# --------------------------------------------------------------------------- #
# Fake settings (never the real app config singleton) + fake ports
# --------------------------------------------------------------------------- #
@dataclass
class FakeSettings:
    environment: str = "development"
    lighter_environment: str = "testnet"
    mainnet_registration_enabled: bool = False
    mainnet_l1_rpc_url: str = ""


def armed_settings(**overrides) -> FakeSettings:
    """A fully-armed mainnet registration settings object, with optional overrides."""
    base = dict(
        environment="production",
        lighter_environment="mainnet",
        mainnet_registration_enabled=True,
        mainnet_l1_rpc_url="https://rpc.mainnet.example/l1",
    )
    base.update(overrides)
    return FakeSettings(**base)


class FakeReads:
    def __init__(self, *, accounts, pubkey=None):
        self._accounts = list(accounts)
        self._pubkey = pubkey

    async def accounts_by_l1_address(self, *, l1_address):
        return list(self._accounts)

    async def registered_public_key(self, *, account_index, api_key_index):
        return self._pubkey


class FakeKeygen:
    def __init__(self, pair=("0xPUB0", "fp-0")):
        self._pair = pair
        self._private = PRIVATE_SENTINEL  # never returned

    def generate_keypair(self):
        return self._pair


class FakeOwnerSigner:
    def __init__(self, *, available=True):
        self._available = available
        self.signed = []

    def is_available(self):
        return self._available

    def sign_change_pub_key(self, *, agent_id, environment, request):
        self.signed.append(request)
        return {"tx": "owner-signed-change-pubkey", "chain_id": request.chain_id}

    def sign_revoke(self, *, agent_id, environment, account_index, api_key_index):
        return {"tx": "owner-signed-revoke"}


class FakeSubmit:
    def __init__(self, *, available=True):
        self._available = available
        self.calls = []

    def is_available(self):
        return self._available

    def submit(self, *, agent_id, environment, operation, signed_tx):
        self.calls.append((operation, signed_tx))
        return "sub-mainnet-1"


class FakeOwnerWallet:
    def __init__(self, *, available=True, address="0xAABBccddEEff0011223344556677889900aabbcc"):
        self._available = available
        self._address = address
        self.registered = []

    def is_available(self):
        return self._available

    def owner_address(self, *, agent_id, environment):
        return self._address

    def register_api_key(self, *, agent_id, environment, public_key):
        self.registered.append((agent_id, environment, public_key))
        return "owner-tx-ref-register"

    def revoke_api_key(self, *, agent_id, environment, api_key_index):
        return "owner-tx-ref-revoke"


def _session():
    eng = create_engine("sqlite://")
    SQLModel.metadata.create_all(eng)
    return Session(eng)


def _service(*, settings, reads=None, owner=None, submit=None):
    return LighterRegistrationService(
        reads=reads or FakeReads(accounts=[77], pubkey="0xPUB0"),
        keygen=FakeKeygen(),
        owner_signer=owner or FakeOwnerSigner(),
        submitter=submit or FakeSubmit(),
        settings=settings,
    )


def _mainnet_req(*, chain_id=466324):
    return ChangePubKeyRequest(
        account_index=77,
        api_key_index=0,
        new_public_key="0xPUB0",
        chain_id=chain_id,
        operation="change_pub_key",
    )


def _active_count(session, *, agent_id):
    return len(
        session.exec(
            select(LighterApiKeyBinding).where(
                LighterApiKeyBinding.agent_id == agent_id,
                LighterApiKeyBinding.status == "ACTIVE",
            )
        ).all()
    )


# --------------------------------------------------------------------------- #
# (b) blocked by DEFAULT at service guard AND adapter guard
# --------------------------------------------------------------------------- #
def test_mainnet_blocked_by_default_service_guard():
    # Default (development/testnet) fake settings: mainnet registration refused.
    owner = FakeOwnerSigner()
    submit = FakeSubmit()
    svc = _service(settings=FakeSettings(), owner=owner, submit=submit)
    with _session() as s:
        res = asyncio.run(
            svc.register(
                s, agent_id=1, environment="mainnet",
                owner_l1_address="0xowner", api_key_index=0,
            )
        )
    assert res.state is RegistrationState.ENVIRONMENT_BLOCKED
    # Sanitized reason: environment names + arming state only, no secret.
    assert "mainnet" in res.detail
    assert "production" in res.detail
    assert owner.signed == []
    assert submit.calls == []


def test_mainnet_blocked_by_default_adapter_guard():
    adapter = PrivyOwnerSigningAdapter(
        owner_wallet=FakeOwnerWallet(), settings=FakeSettings()
    )
    with pytest.raises(SignerBoundaryError) as exc:
        adapter.sign_change_pub_key(
            agent_id=1, environment="mainnet", request=_mainnet_req()
        )
    msg = str(exc.value)
    assert "mainnet" in msg
    assert PRIVATE_SENTINEL not in msg


# --------------------------------------------------------------------------- #
# (c) each arming condition individually missing -> blocked
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize(
    "overrides,needle",
    [
        ({"environment": "staging"}, "environment is not 'production'"),
        ({"lighter_environment": "testnet"}, "lighter_environment is not 'mainnet'"),
        ({"mainnet_registration_enabled": False}, "mainnet_registration_enabled is false"),
    ],
)
def test_service_guard_blocks_each_missing_arming_condition(overrides, needle):
    svc = _service(settings=armed_settings(**overrides))
    with _session() as s:
        res = asyncio.run(
            svc.register(
                s, agent_id=2, environment="mainnet",
                owner_l1_address="0xowner", api_key_index=0,
            )
        )
    assert res.state is RegistrationState.ENVIRONMENT_BLOCKED
    assert needle in res.detail
    assert _active_count(s, agent_id=2) == 0


def test_unmet_reasons_helper_lists_each_condition():
    reasons = mainnet_registration_unmet_reasons(FakeSettings())
    joined = " ".join(reasons)
    assert "environment is not 'production'" in joined
    assert "lighter_environment is not 'mainnet'" in joined
    assert "mainnet_registration_enabled is false" in joined
    # Fully armed -> no unmet conditions (RPC is enforced separately at the adapter).
    assert mainnet_registration_unmet_reasons(armed_settings()) == []


# --------------------------------------------------------------------------- #
# (d) fully-armed -> service guard passes; chain ids are the mainnet facts
# --------------------------------------------------------------------------- #
def test_fully_armed_service_guard_passes_and_pins_chain_466324():
    owner = FakeOwnerSigner()
    submit = FakeSubmit()
    reads = FakeReads(accounts=[77], pubkey="0xPUB0")
    svc = _service(settings=armed_settings(), reads=reads, owner=owner, submit=submit)
    with _session() as s:
        res = asyncio.run(
            svc.register(
                s, agent_id=3, environment="mainnet",
                owner_l1_address="0xowner", api_key_index=0,
            )
        )
    assert res.state is RegistrationState.ACTIVE
    assert len(owner.signed) == 1
    req = owner.signed[0]
    assert isinstance(req, ChangePubKeyRequest)
    assert req.chain_id == 466324
    assert submit.calls[0][0] == "change_pub_key"


def test_fully_armed_adapter_signed_tx_carries_mainnet_chain_ids():
    owner = FakeOwnerWallet()
    adapter = PrivyOwnerSigningAdapter(owner_wallet=owner, settings=armed_settings())
    signed = adapter.sign_change_pub_key(
        agent_id=5, environment="mainnet", request=_mainnet_req()
    )
    assert signed["operation"] == "change_pub_key"
    assert signed["l1_chain_id"] == 4663
    assert signed["signing_domain_chain_id"] == 466324
    preview = signed["intent_preview"]
    assert preview["l1_chain_id"] == 4663
    assert preview["signing_domain_chain_id"] == 466324
    # Full owner address never leaks; no private-key-shaped field anywhere.
    blob = repr(signed)
    assert owner._address not in blob
    assert PRIVATE_SENTINEL not in blob
    for key in _flatten_keys(signed):
        assert "private" not in key.lower() and "secret" not in key.lower()


# --------------------------------------------------------------------------- #
# (e) blank mainnet_l1_rpc_url with everything else armed -> blocked at adapter
# --------------------------------------------------------------------------- #
def test_blank_l1_rpc_url_blocks_owner_signing_when_otherwise_armed():
    settings = armed_settings(mainnet_l1_rpc_url="")
    # Service guard (which does NOT read the RPC) would pass...
    assert mainnet_registration_unmet_reasons(settings) == []
    # ...but owner-signing fails closed because the mainnet L1 config is unavailable.
    adapter = PrivyOwnerSigningAdapter(owner_wallet=FakeOwnerWallet(), settings=settings)
    with pytest.raises(SignerBoundaryError) as exc:
        adapter.sign_change_pub_key(
            agent_id=1, environment="mainnet", request=_mainnet_req()
        )
    assert "mainnet_l1_rpc_url" in str(exc.value) or "mainnet L1" in str(exc.value)


def test_mainnet_revoke_requires_full_arming_and_rpc():
    # Blocked by default...
    blocked = PrivyOwnerSigningAdapter(
        owner_wallet=FakeOwnerWallet(), settings=FakeSettings()
    )
    with pytest.raises(SignerBoundaryError):
        blocked.sign_revoke(
            agent_id=9, environment="mainnet", account_index=77, api_key_index=0
        )
    # ...armed revoke pins the mainnet L1 chain id 4663.
    armed = PrivyOwnerSigningAdapter(
        owner_wallet=FakeOwnerWallet(), settings=armed_settings()
    )
    signed = armed.sign_revoke(
        agent_id=9, environment="mainnet", account_index=77, api_key_index=0
    )
    assert signed["operation"] == "revoke_api_key"
    assert signed["l1_chain_id"] == 4663


def _flatten_keys(obj):
    keys = []
    if isinstance(obj, dict):
        for k, v in obj.items():
            keys.append(str(k))
            keys.extend(_flatten_keys(v))
    elif isinstance(obj, (list, tuple)):
        for item in obj:
            keys.extend(_flatten_keys(item))
    return keys
