"""Plan 6A §5 — PRODUCTION registration adapters (offline, mocked httpx / fakes).

No network, no real credentials, no signer process. httpx is driven by
``httpx.MockTransport``; the owner wallet, keygen, and submission are fakes. The API
private key is simulated as living ONLY inside the keygen backend and is asserted never
to cross any adapter boundary. Follows the repo ``asyncio.run`` convention.
"""
from __future__ import annotations

import asyncio

import httpx
import pytest
from sqlmodel import Session, SQLModel, create_engine, select

from app.signer.lighter_boundary import SignerBoundaryError
from app.signer.lighter_registration import (
    ChangePubKeyRequest,
    LighterRegistrationService,
    RegistrationState,
)
from app.signer.lighter_registration_adapters import (
    HttpRegistrationReadAdapter,
    PrivyOwnerSigningAdapter,
    SignerKeygenAdapter,
    SignerSubmitAdapter,
    mask_address,
)
from app.v1.models import LighterApiKeyBinding
from app.venues.lighter.client import LighterReadClient
from app.venues.lighter.config import lighter_base_url

# Private key sentinel that MUST never escape the signer boundary.
PRIVATE_SENTINEL = "0xPRIVATE-SIGNER-ONLY-DO-NOT-LEAK"


# --------------------------------------------------------------------------- #
# Helpers / fakes
# --------------------------------------------------------------------------- #
def _client(handler) -> LighterReadClient:
    transport = httpx.MockTransport(handler)
    return LighterReadClient(
        base_url=lighter_base_url("testnet"),
        http=httpx.AsyncClient(transport=transport),
    )


class FakeOwnerWallet:
    """Stands in for the Privy owner-wallet port. Holds NO exportable key."""

    def __init__(self, *, available=True, address="0xAABBccddEEff0011223344556677889900aabbcc"):
        self._available = available
        self._address = address
        self.registered = []
        self.revoked = []

    def is_available(self):
        return self._available

    def owner_address(self, *, agent_id, environment):
        return self._address

    def register_api_key(self, *, agent_id, environment, public_key):
        self.registered.append((agent_id, environment, public_key))
        return "owner-tx-ref-register"

    def rotate_api_key(self, *, agent_id, environment, new_public_key):
        return "owner-tx-ref-rotate"

    def revoke_api_key(self, *, agent_id, environment, api_key_index):
        self.revoked.append((agent_id, environment, api_key_index))
        return "owner-tx-ref-revoke"


class FakeKeygenBackend:
    def __init__(self, pair=("0xPUB0", "fp-0")):
        self._pair = pair
        self._private = PRIVATE_SENTINEL  # never returned

    def generate_keypair(self):
        return self._pair


class LeakyKeygenBackend:
    def generate_keypair(self):
        return ("0xPUB0", "fp-0", PRIVATE_SENTINEL)  # 3-tuple: must be refused


class FakeSubmitBackend:
    def __init__(self, *, available=True, sub_id="sub-xyz-1"):
        self._available = available
        self._sub_id = sub_id
        self.calls = []

    def is_available(self):
        return self._available

    def submit(self, *, operation, signed_tx):
        self.calls.append((operation, signed_tx))
        return self._sub_id


def _req(*, chain_id=300, operation="change_pub_key", api_key_index=0):
    return ChangePubKeyRequest(
        account_index=77,
        api_key_index=api_key_index,
        new_public_key="0xPUB0",
        chain_id=chain_id,
        operation=operation,
    )


def _session():
    eng = create_engine("sqlite://")
    SQLModel.metadata.create_all(eng)
    return Session(eng)


# --------------------------------------------------------------------------- #
# 1) Read adapter
# --------------------------------------------------------------------------- #
def test_accounts_by_l1_address_parsed_to_sub_account_indices():
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path.endswith("/accountsByL1Address")
        assert request.url.params.get("l1_address") == "0xowner"
        return httpx.Response(
            200,
            json={"code": 200, "sub_accounts": [{"index": 77}, {"index": 91}]},
        )

    adapter = HttpRegistrationReadAdapter(client=_client(handler))
    indices = asyncio.run(adapter.accounts_by_l1_address(l1_address="0xowner"))
    assert indices == [77, 91]


def test_registered_public_key_code_21109_is_none():
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path.endswith("/apikeys")
        return httpx.Response(200, json={"code": 21109, "message": "api key not found"})

    adapter = HttpRegistrationReadAdapter(client=_client(handler))
    pk = asyncio.run(
        adapter.registered_public_key(account_index=77, api_key_index=0)
    )
    assert pk is None


def test_registered_public_key_present_returns_public_key():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "code": 200,
                "api_keys": [
                    {"api_key_index": 0, "public_key": "0xPUB0"},
                    {"api_key_index": 1, "public_key": "0xPUB1"},
                ],
            },
        )

    adapter = HttpRegistrationReadAdapter(client=_client(handler))
    pk = asyncio.run(
        adapter.registered_public_key(account_index=77, api_key_index=1)
    )
    assert pk == "0xPUB1"


# --------------------------------------------------------------------------- #
# 2) Owner-signing adapter
# --------------------------------------------------------------------------- #
def test_owner_signing_available_reflects_underlying_port():
    assert PrivyOwnerSigningAdapter(owner_wallet=FakeOwnerWallet(available=True)).is_available()
    assert not PrivyOwnerSigningAdapter(owner_wallet=FakeOwnerWallet(available=False)).is_available()


def test_owner_sign_rejects_mainnet():
    adapter = PrivyOwnerSigningAdapter(owner_wallet=FakeOwnerWallet())
    with pytest.raises(SignerBoundaryError):
        adapter.sign_change_pub_key(agent_id=1, environment="mainnet", request=_req())


def test_owner_sign_rejects_wrong_signing_chain_id():
    # A request pinned to a non-testnet signing-domain chain id (not 300) is refused —
    # the guard also pins the RH-testnet L1 chain id 46630.
    adapter = PrivyOwnerSigningAdapter(owner_wallet=FakeOwnerWallet())
    with pytest.raises(SignerBoundaryError):
        adapter.sign_change_pub_key(
            agent_id=1, environment="testnet", request=_req(chain_id=466324)
        )


@pytest.mark.parametrize("op", ["withdraw", "transfer", "create_api_key", "arbitrary_transaction"])
def test_owner_sign_rejects_non_change_pub_key_op(op):
    adapter = PrivyOwnerSigningAdapter(owner_wallet=FakeOwnerWallet())
    with pytest.raises(SignerBoundaryError):
        adapter.sign_change_pub_key(
            agent_id=1, environment="testnet", request=_req(operation=op)
        )


def test_owner_sign_rejects_arbitrary_non_request_object():
    adapter = PrivyOwnerSigningAdapter(owner_wallet=FakeOwnerWallet())
    with pytest.raises(SignerBoundaryError):
        adapter.sign_change_pub_key(
            agent_id=1, environment="testnet", request={"to": "0xEVIL", "data": "0xdead"}
        )


def test_owner_sign_produces_masked_preview_no_private_key():
    owner = FakeOwnerWallet(address="0xAABBccddEEff0011223344556677889900aabbcc")
    adapter = PrivyOwnerSigningAdapter(owner_wallet=owner)
    signed = adapter.sign_change_pub_key(
        agent_id=5, environment="testnet", request=_req(api_key_index=2)
    )
    assert signed["operation"] == "change_pub_key"
    assert signed["l1_chain_id"] == 46630
    assert signed["signing_domain_chain_id"] == 300
    preview = signed["intent_preview"]
    # Masked owner address: full address never appears; mask is short.
    assert preview["owner_address_masked"] == mask_address(owner._address)
    blob = repr(signed)
    assert owner._address not in blob
    assert PRIVATE_SENTINEL not in blob
    # No private-key-shaped field anywhere.
    for key in _flatten_keys(signed):
        assert "private" not in key.lower() and "secret" not in key.lower()


def test_owner_sign_fail_closed_when_underlying_unavailable():
    adapter = PrivyOwnerSigningAdapter(owner_wallet=FakeOwnerWallet(available=False))
    assert adapter.is_available() is False
    with pytest.raises(SignerBoundaryError):
        adapter.sign_change_pub_key(agent_id=1, environment="testnet", request=_req())


def test_owner_sign_revoke_pins_chain_and_masks():
    owner = FakeOwnerWallet()
    adapter = PrivyOwnerSigningAdapter(owner_wallet=owner)
    signed = adapter.sign_revoke(
        agent_id=9, environment="testnet", account_index=77, api_key_index=0
    )
    assert signed["operation"] == "revoke_api_key"
    assert signed["l1_chain_id"] == 46630
    assert owner.revoked == [(9, "testnet", 0)]
    with pytest.raises(SignerBoundaryError):
        adapter.sign_revoke(
            agent_id=9, environment="mainnet", account_index=77, api_key_index=0
        )


# --------------------------------------------------------------------------- #
# 3) Keygen adapter
# --------------------------------------------------------------------------- #
def test_keygen_adapter_returns_only_public_material():
    adapter = SignerKeygenAdapter(backend=FakeKeygenBackend(pair=("0xPUBZ", "fp-z")))
    pub, fp = adapter.generate_keypair()
    assert (pub, fp) == ("0xPUBZ", "fp-z")
    assert PRIVATE_SENTINEL not in pub and PRIVATE_SENTINEL not in fp


def test_keygen_adapter_refuses_extra_material():
    adapter = SignerKeygenAdapter(backend=LeakyKeygenBackend())
    with pytest.raises(SignerBoundaryError):
        adapter.generate_keypair()


# --------------------------------------------------------------------------- #
# 4) Submit adapter
# --------------------------------------------------------------------------- #
def test_submit_adapter_returns_only_submission_id():
    backend = FakeSubmitBackend(sub_id="sub-1")
    adapter = SignerSubmitAdapter(backend=backend)
    assert adapter.is_available() is True
    sub = adapter.submit(
        agent_id=1,
        environment="testnet",
        operation="change_pub_key",
        signed_tx={"operation": "change_pub_key", "owner_ref": "r"},
    )
    assert sub == "sub-1"
    assert PRIVATE_SENTINEL not in sub


def test_submit_adapter_rejects_non_registration_op():
    adapter = SignerSubmitAdapter(backend=FakeSubmitBackend())
    with pytest.raises(SignerBoundaryError):
        adapter.submit(
            agent_id=1, environment="testnet", operation="withdraw", signed_tx={}
        )


def test_submit_adapter_fail_closed_when_unavailable():
    adapter = SignerSubmitAdapter(backend=FakeSubmitBackend(available=False))
    assert adapter.is_available() is False
    with pytest.raises(SignerBoundaryError):
        adapter.submit(
            agent_id=1, environment="testnet", operation="change_pub_key", signed_tx={}
        )


def test_submit_adapter_rejects_private_material_in_signed_tx():
    adapter = SignerSubmitAdapter(backend=FakeSubmitBackend())
    with pytest.raises(SignerBoundaryError):
        adapter.submit(
            agent_id=1,
            environment="testnet",
            operation="change_pub_key",
            signed_tx={"private_key": PRIVATE_SENTINEL},
        )


# --------------------------------------------------------------------------- #
# 5) Integration with LighterRegistrationService (the seam fits)
# --------------------------------------------------------------------------- #
def _service(*, owner_available=True):
    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path.endswith("/accountsByL1Address"):
            return httpx.Response(200, json={"code": 200, "sub_accounts": [{"index": 77}]})
        if path.endswith("/apikeys"):
            return httpx.Response(
                200,
                json={"code": 200, "api_keys": [{"api_key_index": 0, "public_key": "0xPUB0"}]},
            )
        return httpx.Response(404, json={"code": 404})

    reads = HttpRegistrationReadAdapter(client=_client(handler))
    return (
        LighterRegistrationService(
            reads=reads,
            keygen=SignerKeygenAdapter(backend=FakeKeygenBackend(pair=("0xPUB0", "fp-0"))),
            owner_signer=PrivyOwnerSigningAdapter(
                owner_wallet=FakeOwnerWallet(available=owner_available)
            ),
            submitter=SignerSubmitAdapter(backend=FakeSubmitBackend()),
        ),
    )[0]


def test_integration_happy_path_registers_active():
    svc = _service(owner_available=True)
    with _session() as s:
        res = asyncio.run(
            svc.register(
                s, agent_id=1, environment="testnet",
                owner_l1_address="0xowner", api_key_index=0,
            )
        )
        assert res.state is RegistrationState.ACTIVE
        assert res.account_index == 77
        assert res.public_key == "0xPUB0"
        rows = s.exec(
            select(LighterApiKeyBinding).where(LighterApiKeyBinding.agent_id == 1)
        ).all()
        assert len(rows) == 1 and rows[0].status == "ACTIVE"
        assert PRIVATE_SENTINEL not in " ".join(
            str(v) for r in rows for v in r.model_dump().values()
        )


def test_integration_owner_unavailable_is_fail_closed():
    svc = _service(owner_available=False)
    with _session() as s:
        res = asyncio.run(
            svc.register(
                s, agent_id=2, environment="testnet",
                owner_l1_address="0xowner", api_key_index=0,
            )
        )
        assert res.state is RegistrationState.OWNER_SIGNING_UNAVAILABLE
        assert not s.exec(
            select(LighterApiKeyBinding).where(LighterApiKeyBinding.agent_id == 2)
        ).all()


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
