"""Plan 6 — LighterApiKeyBinding model constraints + no-private-key guarantee."""
from __future__ import annotations

import pytest
from sqlalchemy.exc import IntegrityError
from sqlmodel import Session, SQLModel, create_engine

from app.v1.models import LighterApiKeyBinding


def _mk(**kw):
    base = dict(
        agent_id=1, environment="testnet", lighter_account_index=10,
        lighter_subaccount_index=0, api_key_index=0, public_key="0xpub",
        public_key_fingerprint="fp", signer_service_id="sig", status="ACTIVE",
        registration_status="REGISTERED",
    )
    base.update(kw)
    return LighterApiKeyBinding(**base)


def _session():
    eng = create_engine("sqlite://")
    SQLModel.metadata.create_all(eng)
    return Session(eng)


def test_model_has_no_private_key_columns():
    cols = set(LighterApiKeyBinding.model_fields)
    for forbidden in ("private_key", "api_private_key", "encrypted_private_key", "secret", "key_blob"):
        assert forbidden not in cols, f"model must not persist {forbidden}"
    assert "public_key" in cols and "public_key_fingerprint" in cols


def test_unique_slot_env_account_apikey_index():
    with _session() as s:
        s.add(_mk(api_key_index=0, lighter_account_index=10)); s.commit()
        s.add(_mk(agent_id=2, api_key_index=0, lighter_account_index=10, status="DISABLED",
                  public_key_fingerprint="fp2"))
        with pytest.raises(IntegrityError):
            s.commit()


def test_one_active_binding_per_agent_env():
    with _session() as s:
        s.add(_mk(agent_id=7, api_key_index=0, status="ACTIVE")); s.commit()
        # a second ACTIVE binding for the same agent+env must fail
        s.add(_mk(agent_id=7, api_key_index=1, lighter_account_index=11, status="ACTIVE",
                  public_key_fingerprint="fp2"))
        with pytest.raises(IntegrityError):
            s.commit()


def test_rotation_allows_active_plus_rotating():
    with _session() as s:
        s.add(_mk(agent_id=8, api_key_index=0, status="ACTIVE")); s.commit()
        # a ROTATING sibling is allowed (partial-unique only constrains ACTIVE)
        s.add(_mk(agent_id=8, api_key_index=1, lighter_account_index=12, status="ROTATING",
                  public_key_fingerprint="fp2"))
        s.commit()  # must not raise
        assert True


@pytest.mark.parametrize("bad", ["FOO", "active", "", "PENDING"])
def test_status_check_constraint(bad):
    with _session() as s:
        s.add(_mk(status=bad))
        with pytest.raises(IntegrityError):
            s.commit()


@pytest.mark.parametrize("env", ["prod", "TESTNET", "", "stage"])
def test_environment_check_constraint(env):
    with _session() as s:
        s.add(_mk(environment=env))
        with pytest.raises(IntegrityError):
            s.commit()
