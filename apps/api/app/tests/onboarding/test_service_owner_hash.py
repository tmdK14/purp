"""Prepared-command-hash binding for the mutating ownership commands (Plan 6A §5).

14 invariants: a correct, non-expired, matching hash permits the mutation; any
missing/incorrect/expired hash, a hash for another action/environment, or a hash
whose bound parameter changed (label / service-principal id / wallet address /
Privy wallet id / authorization-key fingerprint) is rejected timing-safe. Replay
with the same payload does not duplicate rows; the existing confirm/approve gates
remain enforced; no secret appears in a preview or the hash payload.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy.pool import StaticPool
from sqlmodel import Session, SQLModel, create_engine, select

import app.models  # noqa: F401
import app.trading.models  # noqa: F401
import app.v1.models  # noqa: F401
from app.onboarding import service, service_owner as so
from app.onboarding.service import OnboardingError
from app.v1.models import AgentPrivyWallet

_WALLET = "0xD32b2AEF6c3e61e28f91CC4D75140542607D7b35"
_PRIVY_WALLET = "vbiny9l26yv62moct73vsxe6"


def _phrase() -> str:
    return service.expected_confirm_phrase("testnet")


def _no_secret(obj) -> bool:
    import json

    d = json.dumps(obj, default=str).lower()
    return not any(t in d for t in ("private", "secret", "seed", "mnemonic"))


@pytest.fixture()
def session():
    engine = create_engine(
        "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool
    )
    SQLModel.metadata.create_all(engine)
    with Session(engine) as value:
        yield value


def _svc_preview(idem="svc-h", label="Purp Staging Operator"):
    return so.service_owner_creation_preview(
        environment="testnet", idempotency_key=idem, label=label
    )


def _make_service_owner(session, *, idem="svc-base", label="Purp Staging Operator") -> int:
    pv = _svc_preview(idem=idem, label=label)
    return so.create_service_owner(
        session, environment="testnet", idempotency_key=idem, label=label,
        confirm_phrase=_phrase(), approved=True,
        prepared_command_hash=pv["prepared_command_hash"], expires_at=pv["expires_at"],
    )["service_principal_id"]


def _assoc_preview(spid, idem="a-h", privy=_PRIVY_WALLET, addr=_WALLET):
    return so.server_wallet_association_preview(
        environment="testnet", privy_wallet_id=privy, wallet_address=addr,
        service_principal_id=spid, idempotency_key=idem,
    )


# h1 — correct hash permits the mutation
def test_correct_hash_permits_mutation(session):
    pv = _svc_preview()
    r = so.create_service_owner(
        session, environment="testnet", idempotency_key="svc-h",
        confirm_phrase=_phrase(), approved=True,
        prepared_command_hash=pv["prepared_command_hash"], expires_at=pv["expires_at"],
    )
    assert r["mutation"] is True and r["principal_type"] == "SERVICE"


# h2 — missing hash rejects
def test_missing_hash_rejects(session):
    with pytest.raises(OnboardingError):
        so.create_service_owner(
            session, environment="testnet", idempotency_key="svc-h",
            confirm_phrase=_phrase(), approved=True,
            prepared_command_hash=None, expires_at=_svc_preview()["expires_at"],
        )


# h3 — incorrect hash rejects
def test_incorrect_hash_rejects(session):
    with pytest.raises(OnboardingError):
        so.create_service_owner(
            session, environment="testnet", idempotency_key="svc-h",
            confirm_phrase=_phrase(), approved=True,
            prepared_command_hash="0" * 64, expires_at=_svc_preview()["expires_at"],
        )


# h4 — expired hash rejects
def test_expired_hash_rejects(session):
    past = (datetime.now(timezone.utc) - timedelta(minutes=1)).isoformat()
    intent = so._service_owner_intent(
        environment="testnet", label="Purp Staging Operator", idempotency_key="svc-h"
    )
    h = so._canonical_hash({**intent, "expires_at": past})
    with pytest.raises(OnboardingError):
        so.create_service_owner(
            session, environment="testnet", idempotency_key="svc-h",
            confirm_phrase=_phrase(), approved=True,
            prepared_command_hash=h, expires_at=past,
        )


# h5 — hash for another action rejects
def test_hash_for_another_action_rejects(session):
    spid = _make_service_owner(session)
    pv = _assoc_preview(spid)  # association hash used on a service-owner mutation
    with pytest.raises(OnboardingError):
        so.create_service_owner(
            session, environment="testnet", idempotency_key="svc-h2",
            confirm_phrase=_phrase(), approved=True,
            prepared_command_hash=pv["prepared_command_hash"], expires_at=pv["expires_at"],
        )


# h6 — hash for another environment rejects
def test_hash_for_another_environment_rejects(session):
    exp = (datetime.now(timezone.utc) + timedelta(minutes=10)).isoformat()
    intent = so._service_owner_intent(
        environment="testnet-other", label="Purp Staging Operator", idempotency_key="svc-h"
    )
    h = so._canonical_hash({**intent, "expires_at": exp})
    with pytest.raises(OnboardingError):
        so.create_service_owner(
            session, environment="testnet", idempotency_key="svc-h",
            confirm_phrase=_phrase(), approved=True,
            prepared_command_hash=h, expires_at=exp,
        )


# h7 — changed service label rejects
def test_changed_service_label_rejects(session):
    pv = _svc_preview(label="Original Label")
    with pytest.raises(OnboardingError):
        so.create_service_owner(
            session, environment="testnet", idempotency_key="svc-h",
            label="Tampered Label", confirm_phrase=_phrase(), approved=True,
            prepared_command_hash=pv["prepared_command_hash"], expires_at=pv["expires_at"],
        )


# h8 — changed service-principal id rejects
def test_changed_service_principal_id_rejects(session):
    spid = _make_service_owner(session, idem="svc-a")
    other = _make_service_owner(session, idem="svc-b", label="Other")
    pv = _assoc_preview(spid, idem="a-h8")  # hash bound to spid
    with pytest.raises(OnboardingError):
        so.associate_server_wallet(
            session, environment="testnet", privy_wallet_id=_PRIVY_WALLET,
            wallet_address=_WALLET, service_principal_id=other, idempotency_key="a-h8",
            confirm_phrase=_phrase(), approved=True,
            prepared_command_hash=pv["prepared_command_hash"], expires_at=pv["expires_at"],
        )


# h9 — changed wallet address rejects
def test_changed_wallet_address_rejects(session):
    spid = _make_service_owner(session)
    pv = _assoc_preview(spid, idem="a-h9")
    with pytest.raises(OnboardingError):
        so.associate_server_wallet(
            session, environment="testnet", privy_wallet_id=_PRIVY_WALLET,
            wallet_address="0x1111111111111111111111111111111111111111",
            service_principal_id=spid, idempotency_key="a-h9",
            confirm_phrase=_phrase(), approved=True,
            prepared_command_hash=pv["prepared_command_hash"], expires_at=pv["expires_at"],
        )


# h10 — changed Privy wallet id rejects
def test_changed_privy_wallet_id_rejects(session):
    spid = _make_service_owner(session)
    pv = _assoc_preview(spid, idem="a-h10")
    with pytest.raises(OnboardingError):
        so.associate_server_wallet(
            session, environment="testnet", privy_wallet_id="tampered-wallet-id",
            wallet_address=_WALLET, service_principal_id=spid, idempotency_key="a-h10",
            confirm_phrase=_phrase(), approved=True,
            prepared_command_hash=pv["prepared_command_hash"], expires_at=pv["expires_at"],
        )


# h11 — changed authorization-key fingerprint rejects
def test_changed_authorization_key_fingerprint_rejects(session, monkeypatch):
    spid = _make_service_owner(session)
    monkeypatch.setattr(so, "_auth_key_fingerprint", lambda: "aaaaaaaaaaaa")
    pv = _assoc_preview(spid, idem="a-h11")
    monkeypatch.setattr(so, "_auth_key_fingerprint", lambda: "bbbbbbbbbbbb")
    with pytest.raises(OnboardingError):
        so.associate_server_wallet(
            session, environment="testnet", privy_wallet_id=_PRIVY_WALLET,
            wallet_address=_WALLET, service_principal_id=spid, idempotency_key="a-h11",
            confirm_phrase=_phrase(), approved=True,
            prepared_command_hash=pv["prepared_command_hash"], expires_at=pv["expires_at"],
        )


# h12 — idempotent replay with the same payload does not duplicate rows
def test_idempotent_replay_same_payload_no_duplicate(session):
    spid = _make_service_owner(session)

    def _assoc():
        pv = _assoc_preview(spid, idem="a-h12")
        return so.associate_server_wallet(
            session, environment="testnet", privy_wallet_id=_PRIVY_WALLET,
            wallet_address=_WALLET, service_principal_id=spid, idempotency_key="a-h12",
            confirm_phrase=_phrase(), approved=True,
            prepared_command_hash=pv["prepared_command_hash"], expires_at=pv["expires_at"],
        )

    _assoc()
    _assoc()  # replay
    rows = session.exec(
        select(AgentPrivyWallet).where(
            AgentPrivyWallet.privy_wallet_id == _PRIVY_WALLET,
            AgentPrivyWallet.status == "ACTIVE",
        )
    ).all()
    assert len(rows) == 1


# h13 — existing confirm/approve gates remain enforced even with a valid hash
def test_existing_gates_still_enforced_with_valid_hash(session):
    pv = _svc_preview()
    with pytest.raises(OnboardingError):  # missing approval
        so.create_service_owner(
            session, environment="testnet", idempotency_key="svc-h",
            confirm_phrase=_phrase(), approved=False,
            prepared_command_hash=pv["prepared_command_hash"], expires_at=pv["expires_at"],
        )
    with pytest.raises(OnboardingError):  # wrong confirm phrase
        so.create_service_owner(
            session, environment="testnet", idempotency_key="svc-h",
            confirm_phrase="WRONG", approved=True,
            prepared_command_hash=pv["prepared_command_hash"], expires_at=pv["expires_at"],
        )


# h14 — no secret in a preview or the hash payload
def test_no_secret_in_preview_or_hash_payload(session):
    spid = _make_service_owner(session)
    pv1 = _svc_preview()
    pv2 = _assoc_preview(spid)
    assert _no_secret(pv1) and _no_secret(pv2)
    assert len(pv1["prepared_command_hash"]) == 64
    assert len(pv2["prepared_command_hash"]) == 64
