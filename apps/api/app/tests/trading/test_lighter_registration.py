"""Plan 6A — Lighter API-key REGISTRATION orchestration (offline, mocked ports).

Everything is mocked/injected: no network, no real credentials, no signer process.
Follows the repo's ``asyncio.run`` convention (no asyncio auto-mode configured).

The private key is simulated as living ONLY inside the signer (``FakeKeygen._private``):
it is NEVER returned by ``generate_keypair`` and these tests assert it never appears in
any persisted binding, result object, or captured log.
"""
from __future__ import annotations

import asyncio
import logging

import pytest
from sqlmodel import Session, SQLModel, create_engine, select

from app.signer.lighter_boundary import DENIED_OPERATIONS, SignerBoundaryError
from app.signer.lighter_registration import (
    REGISTRATION_ALLOWED_OPERATIONS,
    ChangePubKeyRequest,
    FailClosedOwnerSigner,
    LighterRegistrationService,
    RegistrationState,
    SubmissionUnavailable,
    UnavailableKeygen,
    UnavailableRegistrationReads,
    assert_registration_operation,
)
from app.v1.models import LighterApiKeyBinding

# A private key sentinel that MUST never escape the signer boundary.
PRIVATE_SENTINEL = "0xPRIVATE-SIGNER-ONLY-DO-NOT-LEAK"


# --------------------------------------------------------------------------- #
# Injected fakes (no network / no real keys)
# --------------------------------------------------------------------------- #
class FakeReads:
    def __init__(self, *, accounts, pubkey=None):
        self._accounts = list(accounts)
        # ``pubkey`` may be a str, None, or a list consumed per call (sequence).
        self._pubkey = pubkey
        self.discover_calls = 0
        self.verify_calls = 0

    async def accounts_by_l1_address(self, *, l1_address):
        self.discover_calls += 1
        return list(self._accounts)

    async def registered_public_key(self, *, account_index, api_key_index):
        self.verify_calls += 1
        if isinstance(self._pubkey, list):
            if not self._pubkey:
                return None
            return self._pubkey.pop(0)
        return self._pubkey


class FakeKeygen:
    """Simulates the isolated signer: the private key stays here and is never returned."""

    def __init__(self, keypairs=None):
        self._pairs = list(keypairs) if keypairs else [("0xPUB0", "fp-PUB0")]
        self._i = 0
        # The private key lives ONLY inside this stand-in for the signer secret store.
        self._private = PRIVATE_SENTINEL

    def generate_keypair(self):
        pair = self._pairs[min(self._i, len(self._pairs) - 1)]
        self._i += 1
        return pair  # (public_key, fingerprint) ONLY


class FakeOwnerSigner:
    def __init__(self, *, available=True):
        self._available = available
        self.signed = []
        self.revokes = []

    def is_available(self):
        return self._available

    def sign_change_pub_key(self, *, agent_id, environment, request):
        self.signed.append(request)
        return {"tx": "owner-signed-change-pubkey", "chain_id": request.chain_id}

    def sign_revoke(self, *, agent_id, environment, account_index, api_key_index):
        self.revokes.append((account_index, api_key_index))
        return {"tx": "owner-signed-revoke"}


class FakeSubmit:
    def __init__(self, *, available=True):
        self._available = available
        self.calls = []

    def is_available(self):
        return self._available

    def submit(self, *, agent_id, environment, operation, signed_tx):
        self.calls.append((operation, signed_tx))
        return "sub-abc-123"


# --------------------------------------------------------------------------- #
# Helpers
# --------------------------------------------------------------------------- #
def _session():
    eng = create_engine("sqlite://")
    SQLModel.metadata.create_all(eng)
    return Session(eng)


def _service(*, reads, keygen=None, owner=None, submit=None):
    return LighterRegistrationService(
        reads=reads,
        keygen=keygen or FakeKeygen(),
        owner_signer=owner or FakeOwnerSigner(),
        submitter=submit or FakeSubmit(),
    )


def _seed_active(session, *, agent_id, account_index, api_key_index, public_key, fingerprint):
    b = LighterApiKeyBinding(
        agent_id=agent_id,
        environment="testnet",
        lighter_account_index=account_index,
        lighter_subaccount_index=0,
        api_key_index=api_key_index,
        public_key=public_key,
        public_key_fingerprint=fingerprint,
        signer_service_id="purp-lighter-signer",
        registration_status="REGISTERED",
        status="ACTIVE",
    )
    session.add(b)
    session.commit()
    session.refresh(b)
    return b


def _active_count(session, *, agent_id):
    return len(
        session.exec(
            select(LighterApiKeyBinding).where(
                LighterApiKeyBinding.agent_id == agent_id,
                LighterApiKeyBinding.status == "ACTIVE",
            )
        ).all()
    )


def _all_row_text(session):
    """Concatenate every stored column value across all binding rows (for leak checks)."""
    rows = session.exec(select(LighterApiKeyBinding)).all()
    parts = []
    for r in rows:
        for value in r.model_dump().values():
            parts.append(str(value))
    return " ".join(parts)


# --------------------------------------------------------------------------- #
# Owner-account discovery
# --------------------------------------------------------------------------- #
def test_owner_index_discovery_found_drives_account():
    reads = FakeReads(accounts=[77], pubkey="0xPUB0")
    svc = _service(reads=reads)
    with _session() as s:
        res = asyncio.run(
            svc.register(
                s, agent_id=1, environment="testnet",
                owner_l1_address="0xowner", api_key_index=0,
            )
        )
    assert res.state is RegistrationState.ACTIVE
    assert res.account_index == 77
    assert reads.discover_calls == 1


def test_owner_index_not_found_is_typed_and_inert():
    reads = FakeReads(accounts=[], pubkey="0xPUB0")
    keygen = FakeKeygen()
    owner = FakeOwnerSigner()
    submit = FakeSubmit()
    svc = _service(reads=reads, keygen=keygen, owner=owner, submit=submit)
    with _session() as s:
        res = asyncio.run(
            svc.register(
                s, agent_id=1, environment="testnet",
                owner_l1_address="0xnope", api_key_index=0,
            )
        )
        assert res.state is RegistrationState.OWNER_ACCOUNT_NOT_FOUND
        # Nothing downstream ran: no keygen, no owner sign, no submit, no binding.
        assert keygen._i == 0
        assert owner.signed == []
        assert submit.calls == []
        assert _active_count(s, agent_id=1) == 0


# --------------------------------------------------------------------------- #
# Keygen returns only a public key (no private material reaches the service)
# --------------------------------------------------------------------------- #
def test_keygen_returns_only_public_key_no_private_material():
    keygen = FakeKeygen(keypairs=[("0xPUBX", "fp-X")])
    reads = FakeReads(accounts=[5], pubkey="0xPUBX")
    svc = _service(reads=reads, keygen=keygen)
    with _session() as s:
        res = asyncio.run(
            svc.register(
                s, agent_id=2, environment="testnet",
                owner_l1_address="0xowner", api_key_index=0,
            )
        )
        assert res.state is RegistrationState.ACTIVE
        # The service holds no attribute naming private material.
        for name in vars(svc):
            assert "private" not in name.lower() and "secret" not in name.lower()
        # The private sentinel appears nowhere the service can reach.
        assert PRIVATE_SENTINEL not in _all_row_text(s)
        assert PRIVATE_SENTINEL not in repr(res)


def test_keygen_returning_extra_material_is_refused():
    class LeakyKeygen:
        def generate_keypair(self):
            return ("0xPUB", "fp", PRIVATE_SENTINEL)  # 3-tuple: refuse

    reads = FakeReads(accounts=[5], pubkey="0xPUB")
    svc = _service(reads=reads, keygen=LeakyKeygen())
    with _session() as s:
        with pytest.raises(SignerBoundaryError):
            asyncio.run(
                svc.register(
                    s, agent_id=9, environment="testnet",
                    owner_l1_address="0xowner", api_key_index=0,
                )
            )


# --------------------------------------------------------------------------- #
# Registration payload pins chain_id 300
# --------------------------------------------------------------------------- #
def test_registration_payload_uses_chain_id_300():
    owner = FakeOwnerSigner()
    reads = FakeReads(accounts=[12], pubkey="0xPUB0")
    svc = _service(reads=reads, owner=owner)
    with _session() as s:
        asyncio.run(
            svc.register(
                s, agent_id=3, environment="testnet",
                owner_l1_address="0xowner", api_key_index=4,
            )
        )
    assert len(owner.signed) == 1
    req = owner.signed[0]
    assert isinstance(req, ChangePubKeyRequest)
    assert req.chain_id == 300
    assert req.api_key_index == 4
    assert req.new_public_key == "0xPUB0"


# --------------------------------------------------------------------------- #
# Owner signing unavailable -> typed fail-closed, no submit
# --------------------------------------------------------------------------- #
def test_owner_signing_unavailable_fails_closed_no_submit():
    owner = FailClosedOwnerSigner()
    submit = FakeSubmit()
    reads = FakeReads(accounts=[8], pubkey="0xPUB0")
    svc = _service(reads=reads, owner=owner, submit=submit)
    with _session() as s:
        res = asyncio.run(
            svc.register(
                s, agent_id=4, environment="testnet",
                owner_l1_address="0xowner", api_key_index=0,
            )
        )
        assert res.state is RegistrationState.OWNER_SIGNING_UNAVAILABLE
        assert submit.calls == []            # never submitted
        assert reads.verify_calls == 0       # never verified
        assert _active_count(s, agent_id=4) == 0


def test_submission_unavailable_fails_closed():
    reads = FakeReads(accounts=[8], pubkey="0xPUB0")
    svc = _service(reads=reads, submit=SubmissionUnavailable())
    with _session() as s:
        res = asyncio.run(
            svc.register(
                s, agent_id=44, environment="testnet",
                owner_l1_address="0xowner", api_key_index=0,
            )
        )
        assert res.state is RegistrationState.SUBMISSION_UNAVAILABLE
        assert _active_count(s, agent_id=44) == 0


# --------------------------------------------------------------------------- #
# Happy path -> ACTIVE binding persisted (public metadata only)
# --------------------------------------------------------------------------- #
def test_happy_path_persists_active_binding(caplog):
    keygen = FakeKeygen(keypairs=[("0xHAPPYPUB", "fp-happy")])
    reads = FakeReads(accounts=[100], pubkey="0xHAPPYPUB")
    submit = FakeSubmit()
    svc = _service(reads=reads, keygen=keygen, submit=submit)
    with _session() as s:
        with caplog.at_level(logging.INFO):
            res = asyncio.run(
                svc.register(
                    s, agent_id=5, environment="testnet",
                    owner_l1_address="0xowner", api_key_index=2,
                )
            )
        assert res.state is RegistrationState.ACTIVE
        assert res.submission_id == "sub-abc-123"
        assert submit.calls[0][0] == "change_pub_key"

        binding = session_active(s, agent_id=5)
        assert binding.status == "ACTIVE"
        assert binding.registration_status == "REGISTERED"
        assert binding.public_key == "0xHAPPYPUB"
        assert binding.public_key_fingerprint == "fp-happy"
        assert binding.lighter_account_index == 100
        assert binding.api_key_index == 2
        assert binding.registered_at is not None

        # No private material persisted or logged.
        assert PRIVATE_SENTINEL not in _all_row_text(s)
        assert PRIVATE_SENTINEL not in caplog.text
        # The model has no private-key column at all.
        assert not any(
            tok in field.lower()
            for field in LighterApiKeyBinding.model_fields
            for tok in ("private", "secret", "seed", "blob")
        )


def session_active(session, *, agent_id):
    return session.exec(
        select(LighterApiKeyBinding).where(
            LighterApiKeyBinding.agent_id == agent_id,
            LighterApiKeyBinding.status == "ACTIVE",
        )
    ).one()


# --------------------------------------------------------------------------- #
# Verify mismatch -> failure, no ACTIVE binding
# --------------------------------------------------------------------------- #
def test_verify_mismatch_is_failure_no_active_binding():
    keygen = FakeKeygen(keypairs=[("0xSIGNERPUB", "fp")])
    # Venue reports a DIFFERENT registered key than the signer's.
    reads = FakeReads(accounts=[3], pubkey="0xATTACKERPUB")
    svc = _service(reads=reads, keygen=keygen)
    with _session() as s:
        res = asyncio.run(
            svc.register(
                s, agent_id=6, environment="testnet",
                owner_l1_address="0xowner", api_key_index=0,
            )
        )
        assert res.state is RegistrationState.VERIFICATION_MISMATCH
        assert _active_count(s, agent_id=6) == 0


# --------------------------------------------------------------------------- #
# 21109 not-registered -> pending (never success)
# --------------------------------------------------------------------------- #
def test_code_21109_not_registered_is_pending_not_success():
    reads = FakeReads(accounts=[3], pubkey=None)  # always "not registered"
    svc = LighterRegistrationService(
        reads=reads,
        keygen=FakeKeygen(),
        owner_signer=FakeOwnerSigner(),
        submitter=FakeSubmit(),
        verify_attempts=3,
    )
    with _session() as s:
        res = asyncio.run(
            svc.register(
                s, agent_id=7, environment="testnet",
                owner_l1_address="0xowner", api_key_index=0,
            )
        )
        assert res.state is RegistrationState.PENDING_VERIFICATION
        assert res.ok() is False
        assert res.submission_id == "sub-abc-123"  # submitted, but not confirmed
        assert reads.verify_calls == 3             # polled up to the bound
        assert _active_count(s, agent_id=7) == 0


def test_verify_eventually_registers_after_pending_polls():
    # First two polls return 21109 (None), the third returns the matching key.
    reads = FakeReads(accounts=[3], pubkey=[None, None, "0xPUB0"])
    svc = LighterRegistrationService(
        reads=reads,
        keygen=FakeKeygen(keypairs=[("0xPUB0", "fp")]),
        owner_signer=FakeOwnerSigner(),
        submitter=FakeSubmit(),
        verify_attempts=5,
    )
    with _session() as s:
        res = asyncio.run(
            svc.register(
                s, agent_id=71, environment="testnet",
                owner_l1_address="0xowner", api_key_index=0,
            )
        )
        assert res.state is RegistrationState.ACTIVE
        assert reads.verify_calls == 3


# --------------------------------------------------------------------------- #
# Rotation: register new api_key_index, transition old binding
# --------------------------------------------------------------------------- #
def test_rotation_transitions_old_to_new():
    keygen = FakeKeygen(keypairs=[("0xNEWPUB", "fp-new")])
    reads = FakeReads(accounts=[10], pubkey="0xNEWPUB")
    svc = _service(reads=reads, keygen=keygen)
    with _session() as s:
        old = _seed_active(
            s, agent_id=8, account_index=10, api_key_index=0,
            public_key="0xOLDPUB", fingerprint="fp-old",
        )
        res = asyncio.run(
            svc.rotate(s, agent_id=8, environment="testnet", new_api_key_index=1)
        )
        assert res.state is RegistrationState.ROTATED
        assert res.api_key_index == 1

        s.refresh(old)
        assert old.status == "REVOKED"
        assert old.revoked_at is not None

        # Exactly one ACTIVE binding remains: the new key.
        assert _active_count(s, agent_id=8) == 1
        new = session_active(s, agent_id=8)
        assert new.api_key_index == 1
        assert new.public_key == "0xNEWPUB"
        assert new.lighter_account_index == 10  # same account


def test_rotation_without_active_binding_is_typed():
    svc = _service(reads=FakeReads(accounts=[10], pubkey="0xNEWPUB"))
    with _session() as s:
        res = asyncio.run(
            svc.rotate(s, agent_id=999, environment="testnet", new_api_key_index=1)
        )
        assert res.state is RegistrationState.NO_ACTIVE_BINDING


# --------------------------------------------------------------------------- #
# Revocation: REVOKED + apikeys-absent verification
# --------------------------------------------------------------------------- #
def test_revocation_marks_revoked_after_absent_verify():
    owner = FakeOwnerSigner()
    submit = FakeSubmit()
    reads = FakeReads(accounts=[10], pubkey=None)  # absent at venue
    svc = _service(reads=reads, owner=owner, submit=submit)
    with _session() as s:
        binding = _seed_active(
            s, agent_id=9, account_index=10, api_key_index=0,
            public_key="0xPUB", fingerprint="fp",
        )
        res = asyncio.run(svc.revoke(s, agent_id=9, environment="testnet"))
        assert res.state is RegistrationState.REVOKED
        assert owner.revokes == [(10, 0)]
        assert submit.calls[0][0] == "revoke_api_key"

        s.refresh(binding)
        assert binding.status == "REVOKED"
        assert binding.registration_status == "REVOKED"
        assert binding.revoked_at is not None
        assert _active_count(s, agent_id=9) == 0


def test_revocation_owner_unavailable_fails_closed():
    submit = FakeSubmit()
    reads = FakeReads(accounts=[10], pubkey=None)
    svc = _service(reads=reads, owner=FailClosedOwnerSigner(), submit=submit)
    with _session() as s:
        _seed_active(
            s, agent_id=90, account_index=10, api_key_index=0,
            public_key="0xPUB", fingerprint="fp",
        )
        res = asyncio.run(svc.revoke(s, agent_id=90, environment="testnet"))
        assert res.state is RegistrationState.OWNER_SIGNING_UNAVAILABLE
        assert submit.calls == []
        assert _active_count(s, agent_id=90) == 1  # still active, not revoked


def test_revocation_key_still_present_stays_pending():
    reads = FakeReads(accounts=[10], pubkey="0xSTILLTHERE")  # not absent
    svc = _service(reads=reads)
    with _session() as s:
        _seed_active(
            s, agent_id=91, account_index=10, api_key_index=0,
            public_key="0xSTILLTHERE", fingerprint="fp",
        )
        res = asyncio.run(svc.revoke(s, agent_id=91, environment="testnet"))
        assert res.state is RegistrationState.PENDING_VERIFICATION
        assert _active_count(s, agent_id=91) == 1  # not revoked yet


# --------------------------------------------------------------------------- #
# Withdrawal / transfer / generic-sign denied by the boundary
# --------------------------------------------------------------------------- #
def test_registration_scope_is_create_cancel_close_only():
    assert REGISTRATION_ALLOWED_OPERATIONS == {"create_order", "cancel_order", "close_position"}
    for op in ("create_order", "cancel_order", "close_position"):
        assert assert_registration_operation(op) == op


@pytest.mark.parametrize(
    "op",
    ["withdraw", "transfer", "transfer_same_master_account", "change_api_key",
     "create_api_key", "update_leverage", "sign_bytes", "generic_sdk_call",
     "arbitrary_transaction", "modify_order", "cancel_all_orders", "deposit"],
)
def test_denied_or_out_of_scope_operations_are_rejected(op):
    with pytest.raises(SignerBoundaryError):
        assert_registration_operation(op)


def test_service_exposes_no_fund_movement_methods():
    svc = _service(reads=FakeReads(accounts=[1], pubkey="0xPUB0"))
    for forbidden in ("withdraw", "transfer", "deposit", "sign_bytes", "generic_sdk_call"):
        assert not hasattr(svc, forbidden)


def test_all_denied_boundary_ops_are_rejected_by_registration_boundary():
    for op in DENIED_OPERATIONS:
        with pytest.raises(SignerBoundaryError):
            assert_registration_operation(op)


# --------------------------------------------------------------------------- #
# Testnet-only guard
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize("env", ["mainnet", "development", "staging", "production", "prod", ""])
def test_testnet_only_guard_rejects_non_testnet(env):
    reads = FakeReads(accounts=[1], pubkey="0xPUB0")
    keygen = FakeKeygen()
    owner = FakeOwnerSigner()
    submit = FakeSubmit()
    svc = _service(reads=reads, keygen=keygen, owner=owner, submit=submit)
    with _session() as s:
        res = asyncio.run(
            svc.register(
                s, agent_id=1, environment=env,
                owner_l1_address="0xowner", api_key_index=0,
            )
        )
        assert res.state is RegistrationState.ENVIRONMENT_BLOCKED
        # Guard runs before anything else: no discovery, keygen, sign, or submit.
        assert reads.discover_calls == 0
        assert keygen._i == 0
        assert owner.signed == []
        assert submit.calls == []


def test_testnet_only_guard_blocks_rotation_and_revocation():
    svc = _service(reads=FakeReads(accounts=[1], pubkey="0xPUB0"))
    with _session() as s:
        r1 = asyncio.run(
            svc.rotate(s, agent_id=1, environment="mainnet", new_api_key_index=1)
        )
        r2 = asyncio.run(svc.revoke(s, agent_id=1, environment="mainnet"))
        assert r1.state is RegistrationState.ENVIRONMENT_BLOCKED
        assert r2.state is RegistrationState.ENVIRONMENT_BLOCKED


# --------------------------------------------------------------------------- #
# Global secret-leak sweep over a full happy-path run
# --------------------------------------------------------------------------- #
def test_no_secret_in_result_binding_or_logs(caplog):
    keygen = FakeKeygen(keypairs=[("0xPUBZ", "fp-z")])
    reads = FakeReads(accounts=[42], pubkey="0xPUBZ")
    svc = _service(reads=reads, keygen=keygen)
    with _session() as s:
        with caplog.at_level(logging.DEBUG):
            res = asyncio.run(
                svc.register(
                    s, agent_id=15, environment="testnet",
                    owner_l1_address="0xowner", api_key_index=0,
                )
            )
        assert res.state is RegistrationState.ACTIVE
        blob = " ".join([repr(res), _all_row_text(s), caplog.text])
        for needle in (PRIVATE_SENTINEL, "PRIVATE", "SECRET", "mnemonic", "seed"):
            assert needle not in blob


# --------------------------------------------------------------------------- #
# Fail-closed defaults are inert without credentials
# --------------------------------------------------------------------------- #
def test_default_ports_are_fail_closed():
    with pytest.raises(SignerBoundaryError):
        UnavailableKeygen().generate_keypair()
    assert FailClosedOwnerSigner().is_available() is False
    assert SubmissionUnavailable().is_available() is False
    with pytest.raises(SignerBoundaryError):
        asyncio.run(UnavailableRegistrationReads().accounts_by_l1_address(l1_address="0x"))
