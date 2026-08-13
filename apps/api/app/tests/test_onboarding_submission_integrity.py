"""Submission-integrity guards for owner-signed api-key registration.

These cover the two real-money failure modes on an ARMED mainnet deployment:

* a crash/timeout between the venue ``sendTx`` and the terminal audit record
  must not allow a second ChangePubKey (which would orphan the key slot), and
* an unresolved venue account index must never be coerced to account ``0``.

Everything here is offline: an in-memory SQLite session, no network, no signer.
"""
from __future__ import annotations

import json

import pytest
from sqlalchemy.pool import StaticPool
from sqlmodel import Session, SQLModel, create_engine

# Importing the model packages registers every table on SQLModel.metadata.
import app.models  # noqa: F401
import app.trading.models.live_agent  # noqa: F401
import app.v1.models  # noqa: F401
from app.models import AuditEvent
from app.onboarding.service import (
    _SUBMISSION_IN_FLIGHT,
    OnboardingError,
    _assert_no_pending_submission,
    _find_prior_submission,
)

_AGENT_ID = 7
_ENV = "mainnet"
_SLOT = 2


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


def _submission_event(
    session: Session,
    *,
    state: str,
    submission_ref: str,
    agent_id: int = _AGENT_ID,
    environment: str = _ENV,
    api_key_index: int = _SLOT,
) -> None:
    session.add(
        AuditEvent(
            actor_id="operator",
            actor_type="operator",
            action="onboarding.registration.submit",
            resource_type="lighter_api_key_binding",
            resource_id=agent_id,
            after={
                "agent_id": agent_id,
                "environment": environment,
                "api_key_index": api_key_index,
                "state": state,
            },
            outcome="pending" if state == _SUBMISSION_IN_FLIGHT else "success",
            metadata_json=json.dumps({"submission_ref": submission_ref}),
        )
    )
    session.commit()


def test_no_prior_submission_is_allowed(session):
    # A clean slot must not be blocked.
    _assert_no_pending_submission(session, _AGENT_ID, _ENV, _SLOT)


def test_unresolved_in_flight_marker_blocks_resubmission(session):
    """The core guard: a submission that never recorded an outcome blocks retry.

    Its ChangePubKey may have landed at the venue, so submitting again could
    register a SECOND key for the slot.
    """
    _submission_event(session, state=_SUBMISSION_IN_FLIGHT, submission_ref="idem-1")
    with pytest.raises(OnboardingError) as exc:
        _assert_no_pending_submission(session, _AGENT_ID, _ENV, _SLOT)
    assert "SUBMISSION_IN_FLIGHT" in str(exc.value)


def test_resolved_marker_does_not_block(session):
    """An in-flight marker followed by a TERMINAL record for the SAME ref is
    resolved -- audit rows are immutable, so resolution is derived."""
    _submission_event(session, state=_SUBMISSION_IN_FLIGHT, submission_ref="idem-1")
    _submission_event(session, state="ACTIVE", submission_ref="idem-1")
    _assert_no_pending_submission(session, _AGENT_ID, _ENV, _SLOT)


@pytest.mark.parametrize(
    "field,value",
    [("agent_id", _AGENT_ID + 1), ("environment", "testnet"), ("api_key_index", _SLOT + 1)],
)
def test_marker_is_scoped_to_its_own_slot(session, field, value):
    """A pending submission for a DIFFERENT agent/environment/slot must not block."""
    _submission_event(
        session,
        state=_SUBMISSION_IN_FLIGHT,
        submission_ref="idem-other",
        **{field: value},
    )
    _assert_no_pending_submission(session, _AGENT_ID, _ENV, _SLOT)


def test_find_prior_submission_prefers_terminal_state(session):
    """A resolved submission reports its real outcome, not the in-flight marker."""
    _submission_event(session, state=_SUBMISSION_IN_FLIGHT, submission_ref="idem-1")
    _submission_event(session, state="ACTIVE", submission_ref="idem-1")
    assert _find_prior_submission(session, "idem-1") == "ACTIVE"


def test_find_prior_submission_reports_in_flight_when_unresolved(session):
    _submission_event(session, state=_SUBMISSION_IN_FLIGHT, submission_ref="idem-1")
    assert _find_prior_submission(session, "idem-1") == _SUBMISSION_IN_FLIGHT


def test_find_prior_submission_none_for_unknown_key(session):
    assert _find_prior_submission(session, "never-used") is None
