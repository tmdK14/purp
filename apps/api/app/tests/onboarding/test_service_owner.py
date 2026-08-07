"""Service-principal ownership + APPLICATION_CONTROLLED server-wallet association
+ AWAITING_LIGHTER_ACCOUNT gating (Plan 6A §9, 17 invariants).

Testnet/staging-only, fail-closed, no network (account lookups are injected /
monkeypatched), no private wallet material in any output.
"""
from __future__ import annotations

import json

import pytest
from eth_account import Account
from eth_account.messages import encode_defunct
from sqlalchemy.exc import IntegrityError
from sqlalchemy.pool import StaticPool
from sqlmodel import Session, SQLModel, create_engine, select

import app.models  # noqa: F401
import app.trading.models  # noqa: F401
import app.v1.models  # noqa: F401
from app.models import AuditEvent
from app.onboarding import service, service_owner as so
from app.onboarding.service import OnboardingError
from app.v1.models import AgentPrivyWallet, User

_WALLET = "0xD32b2AEF6c3e61e28f91CC4D75140542607D7b35"
_PRIVY_WALLET = "vbiny9l26yv62moct73vsxe6"


def _phrase() -> str:
    return service.expected_confirm_phrase("testnet")


@pytest.fixture()
def session():
    engine = create_engine(
        "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool
    )
    SQLModel.metadata.create_all(engine)
    with Session(engine) as value:
        yield value


def _account_not_found(url, timeout):
    return {"status_code": 400, "json": {"code": 21100, "message": "account not found"}}


def _account_present(url, timeout):
    return {"status_code": 200, "json": {"code": 200, "accounts": [{"account_index": 7}]}}


def _service_owner(session, *, idem="svc-1") -> int:
    pv = so.service_owner_creation_preview(environment="testnet", idempotency_key=idem)
    r = so.create_service_owner(
        session, environment="testnet", idempotency_key=idem,
        confirm_phrase=_phrase(), approved=True,
        prepared_command_hash=pv["prepared_command_hash"], expires_at=pv["expires_at"],
    )
    return r["service_principal_id"]


def _associate(session, spid, *, idem="a-1"):
    pv = so.server_wallet_association_preview(
        environment="testnet", privy_wallet_id=_PRIVY_WALLET, wallet_address=_WALLET,
        service_principal_id=spid, idempotency_key=idem,
    )
    return so.associate_server_wallet(
        session, environment="testnet", privy_wallet_id=_PRIVY_WALLET,
        wallet_address=_WALLET, service_principal_id=spid, idempotency_key=idem,
        confirm_phrase=_phrase(), approved=True,
        prepared_command_hash=pv["prepared_command_hash"], expires_at=pv["expires_at"],
    )


def _no_secret(obj) -> bool:
    d = json.dumps(obj, default=str).lower()
    return not any(t in d for t in ("private", "secret", "seed", "mnemonic"))


# 1
def test_server_wallet_association_needs_no_privy_user_id(session):
    spid = _service_owner(session)
    _associate(session, spid)
    w = session.exec(
        select(AgentPrivyWallet).where(AgentPrivyWallet.privy_wallet_id == _PRIVY_WALLET)
    ).first()
    assert w.ownership_type == "APPLICATION_CONTROLLED"
    assert w.privy_user_id is None
    assert w.agent_id is None


# 2
def test_user_controlled_requires_privy_user_id_db_check(session):
    u = User(wallet_address="0x1111111111111111111111111111111111111111")
    session.add(u)
    session.commit()
    # USER_CONTROLLED with NULL privy_user_id violates the coherence CHECK.
    session.add(AgentPrivyWallet(
        user_id=u.id, agent_id=1, privy_user_id=None, privy_wallet_id="w-uc",
        wallet_address="0x2222222222222222222222222222222222222222",
        environment="testnet", policy_id="p", ownership_type="USER_CONTROLLED",
        status="ACTIVE",
    ))
    with pytest.raises(IntegrityError):
        session.commit()
    session.rollback()
    # APPLICATION_CONTROLLED WITH a privy_user_id also violates it.
    session.add(AgentPrivyWallet(
        user_id=u.id, agent_id=None, privy_user_id="pu-x", privy_wallet_id="w-ac",
        wallet_address="0x3333333333333333333333333333333333333333",
        environment="testnet", policy_id="p", ownership_type="APPLICATION_CONTROLLED",
        status="ACTIVE",
    ))
    with pytest.raises(IntegrityError):
        session.commit()
    session.rollback()


# 3
def test_application_controlled_cannot_impersonate_human(session):
    spid = _service_owner(session)
    _associate(session, spid)
    w = session.exec(
        select(AgentPrivyWallet).where(AgentPrivyWallet.privy_wallet_id == _PRIVY_WALLET)
    ).first()
    owner = session.get(User, w.user_id)
    assert owner.is_service_principal is True
    assert owner.principal_type == "SERVICE"
    assert w.agent_id is None and w.privy_user_id is None


# 4
def test_demo_user_is_not_reused(session):
    demo = User(wallet_address="0x00demoUser0000000000000000000000000000")
    session.add(demo)
    session.commit()
    spid = _service_owner(session)
    principal = session.get(User, spid)
    assert principal.id != demo.id
    assert principal.is_service_principal is True
    assert principal.principal_type == "SERVICE"


# 5
def test_service_principal_cannot_log_in(session):
    from app.services.auth import issue_nonce, verify_signature

    wallet = Account.create()
    # A SERVICE principal that (should not, but) carries a real signable address.
    session.add(User(
        wallet_address=wallet.address.lower(), display_name="svc",
        principal_type="SERVICE", is_service_principal=True,
        service_label="Purp Staging Operator", service_environment="testnet",
    ))
    session.commit()
    nonce, record = issue_nonce(session, wallet.address)
    signature = Account.sign_message(
        encode_defunct(text=record.message), wallet.key
    ).signature.hex()
    with pytest.raises(Exception) as exc:
        verify_signature(session, wallet.address, nonce, signature)
    assert getattr(exc.value, "status_code", None) == 401


# 6
def test_duplicate_wallet_association_is_deduped(session):
    spid = _service_owner(session)
    _associate(session, spid, idem="a-1")
    again = _associate(session, spid, idem="a-2")  # same wallet, different key
    assert again["deduped"] is True
    rows = session.exec(
        select(AgentPrivyWallet).where(
            AgentPrivyWallet.privy_wallet_id == _PRIVY_WALLET,
            AgentPrivyWallet.status == "ACTIVE",
        )
    ).all()
    assert len(rows) == 1


# 7
def test_cross_environment_mainnet_association_rejected(session):
    spid = _service_owner(session)
    with pytest.raises(OnboardingError):
        so.associate_server_wallet(
            session, environment="mainnet", privy_wallet_id=_PRIVY_WALLET,
            wallet_address=_WALLET, service_principal_id=spid, idempotency_key="m1",
            confirm_phrase=_phrase(), approved=True,
        )


# 8
def test_dry_run_previews_perform_no_mutation(session):
    before_u = len(session.exec(select(User)).all())
    before_w = len(session.exec(select(AgentPrivyWallet)).all())
    p1 = so.service_owner_creation_preview(environment="testnet")
    p2 = so.server_wallet_association_preview(
        environment="testnet", privy_wallet_id=_PRIVY_WALLET, wallet_address=_WALLET
    )
    assert p1["mutation"] is False and p1["executable"] is False
    assert p2["mutation"] is False and p2["ownership_type"] == "APPLICATION_CONTROLLED"
    assert len(session.exec(select(User)).all()) == before_u
    assert len(session.exec(select(AgentPrivyWallet)).all()) == before_w


# 9
def test_missing_approval_rejects_mutation(session):
    with pytest.raises(OnboardingError):
        so.create_service_owner(
            session, environment="testnet", idempotency_key="k", approved=False,
            confirm_phrase=_phrase(),
        )
    spid_ok = _service_owner(session)
    with pytest.raises(OnboardingError):
        so.associate_server_wallet(
            session, environment="testnet", privy_wallet_id=_PRIVY_WALLET,
            wallet_address=_WALLET, service_principal_id=spid_ok, idempotency_key="k2",
            approved=False, confirm_phrase=_phrase(),
        )


# 10
def test_wrong_confirm_phrase_rejected(session):
    with pytest.raises(OnboardingError):
        so.create_service_owner(
            session, environment="testnet", idempotency_key="k", approved=True,
            confirm_phrase="WRONG-PHRASE",
        )


# 11
def test_account_not_found_maps_to_awaiting(session):
    r = so.lighter_account_status(public_address=_WALLET, transport=_account_not_found)
    assert r["onboarding_state"] == "AWAITING_LIGHTER_ACCOUNT"
    assert r["account_exists"] is False and r["account_index"] is None


def _await_true(monkeypatch):
    monkeypatch.setattr(
        "app.onboarding.service_owner.is_awaiting_lighter_account",
        lambda *, public_address, **_: True,
    )


# 12
def test_awaiting_blocks_live_agent_binding(session, monkeypatch):
    spid = _service_owner(session)
    _associate(session, spid)
    _await_true(monkeypatch)
    with pytest.raises(OnboardingError) as exc:
        service.provision_live_agent(
            session, agent_id=501, owner_user_id=spid, account_index=0,
            subaccount_index=0, api_key_index=0, environment="testnet",
            confirm_phrase=_phrase(),
        )
    assert "AWAITING_LIGHTER_ACCOUNT" in str(exc.value)


# 13
def test_awaiting_blocks_durable_key_generation(session, monkeypatch):
    spid = _service_owner(session)
    _associate(session, spid)
    _await_true(monkeypatch)
    with pytest.raises(OnboardingError) as exc:
        service.build_registration_service(
            session, account_index=0, api_key_index=0, environment="testnet"
        )
    assert "AWAITING_LIGHTER_ACCOUNT" in str(exc.value)


# 14
def test_awaiting_blocks_registration_preparation(session, monkeypatch):
    spid = _service_owner(session)
    _associate(session, spid)
    _await_true(monkeypatch)
    with pytest.raises(OnboardingError) as exc:
        service.prepare_registration(
            session, agent_id=501, environment="testnet", account_index=0, api_key_index=0
        )
    assert "AWAITING_LIGHTER_ACCOUNT" in str(exc.value)


# 15
def test_awaiting_blocks_submission(session, monkeypatch):
    spid = _service_owner(session)
    _associate(session, spid)
    _await_true(monkeypatch)
    prepared = service._registration_command_hash(
        environment="testnet", account_index=0, api_key_index=0
    )
    with pytest.raises(OnboardingError) as exc:
        service.submit_registration(
            session, agent_id=501, environment="testnet", owner_l1_address=_WALLET,
            api_key_index=0, account_index=0, idempotency_key="s1", approved=True,
            confirm_phrase=_phrase(), prepared_command_hash=prepared,
        )
    assert "AWAITING_LIGHTER_ACCOUNT" in str(exc.value)


# 16
def test_real_account_stores_only_verified_index(session):
    r = so.lighter_account_status(public_address=_WALLET, transport=_account_present)
    assert r["onboarding_state"] == "ACCOUNT_PRESENT"
    assert r["account_exists"] is True
    assert r["account_index"] == 7


# 17
def test_no_private_material_in_outputs(session, monkeypatch):
    spid = _service_owner(session)
    a = _associate(session, spid)
    p = so.server_wallet_association_preview(
        environment="testnet", privy_wallet_id=_PRIVY_WALLET, wallet_address=_WALLET
    )
    st = so.lighter_account_status(public_address=_WALLET, transport=_account_not_found)
    assert _no_secret(a) and _no_secret(p) and _no_secret(st)
    for ev in session.exec(select(AuditEvent)).all():
        assert _no_secret(ev.after or {})
