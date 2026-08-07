"""Service-principal ownership + application-controlled server-wallet association
+ Lighter account discovery (Plan 6A, staging/testnet-only).

A Privy server wallet is owned by the Privy authorization key, not by an
authenticated end user. This module models that first-class:

* a ``SERVICE`` :class:`~app.v1.models.User` principal that can NEVER log in
  (enforced structurally + at the auth seam), created via a gated operator path;
* an ``APPLICATION_CONTROLLED`` :class:`~app.v1.models.AgentPrivyWallet` binding
  (no ``privy_user_id``, no agent) tying the server wallet to that principal;
* a read-only Lighter account discovery that returns ``AWAITING_LIGHTER_ACCOUNT``
  when the venue reports ``21100 account not found`` for the owner address.

Everything is testnet-only, fail-closed, dry-run by default, idempotent, and
audited. No private key / seed / mnemonic is ever accepted, stored, or returned.
"""
from __future__ import annotations

import hashlib
import hmac
import json
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Optional

from sqlmodel import Session, select

from app.config import settings
from app.models import AuditEvent
from app.v1.audit import record_audit_event
from app.v1.models import AgentPrivyWallet, User

from app.onboarding.service import (
    LIGHTER_TESTNET_API_BASE,
    OnboardingError,
    TESTNET,
    _ACTOR_ID,
    _require_confirm_phrase,
    mask_address,
    normalize_wallet_address,
    reject_private_key_material,
)

# The computed onboarding state when the owner wallet is valid but the venue has
# no account for it yet (fail-closed: blocks provisioning/keygen/registration).
AWAITING_LIGHTER_ACCOUNT = "AWAITING_LIGHTER_ACCOUNT"

SERVICE_OWNER_CREATE_ACTION = "onboarding.service_owner.create"
SERVER_WALLET_ASSOCIATE_ACTION = "onboarding.server_wallet.associate"

#: Synthetic, NON-signable identifier used as the service principal's
#: ``users.wallet_address`` (unique). It is deliberately NOT a 0x EVM address, so
#: it can never satisfy an EIP-191 sign-in even before the is_service_principal
#: auth guard runs.
_SERVICE_WALLET_PREFIX = "service-principal:"


def _assert_testnet(environment: str) -> None:
    if environment != TESTNET:
        raise OnboardingError(
            f"service-owner operations are testnet-only; refused {environment!r}"
        )


def _expiry() -> str:
    return (datetime.now(timezone.utc) + timedelta(minutes=15)).isoformat()


# --------------------------------------------------------------------------- #
# Prepared-command-hash binding (canonical, deterministic, no secrets)
# --------------------------------------------------------------------------- #
def _canonical_hash(payload: dict[str, Any]) -> str:
    """Deterministic sha256 over canonical JSON (sorted keys, tight separators).

    The payload carries ONLY the fields that can affect the mutation + the expiry
    — never a secret, private key, KEK, or credential value."""
    return hashlib.sha256(
        json.dumps(payload, sort_keys=True, separators=(",", ":"), default=str).encode(
            "utf-8"
        )
    ).hexdigest()


def _service_owner_intent(
    *, environment: str, label: str, idempotency_key: Optional[str]
) -> dict[str, Any]:
    """The canonical mutation intent for create-service-owner (no secrets)."""
    return {
        "action": SERVICE_OWNER_CREATE_ACTION,
        "environment": environment,
        "principal_type": "SERVICE",
        "service_label": label,
        "service_environment": environment,
        "can_login": False,
        "expected_rows": ["users (principal_type=SERVICE, is_service_principal=true)"],
        "idempotency_key": idempotency_key,
    }


def _association_intent(
    *,
    environment: str,
    service_principal_id: Optional[int],
    privy_wallet_id: str,
    wallet_address: str,
    idempotency_key: Optional[str],
) -> dict[str, Any]:
    """The canonical mutation intent for associate-server-wallet.

    The COMPLETE public wallet address, the Privy wallet id, and the NON-secret
    authorization-key fingerprint are bound — never a private key/credential."""
    return {
        "action": SERVER_WALLET_ASSOCIATE_ACTION,
        "environment": environment,
        "service_principal_id": service_principal_id,
        "ownership_type": "APPLICATION_CONTROLLED",
        "wallet_address": normalize_wallet_address(wallet_address),
        "privy_wallet_id": privy_wallet_id,
        "authorization_key_fingerprint": _auth_key_fingerprint(),
        "expected_rows": [
            "agent_privy_wallets (ownership_type=APPLICATION_CONTROLLED, "
            "privy_user_id=NULL, agent_id=NULL, status=ACTIVE)"
        ],
        "idempotency_key": idempotency_key,
    }


def _verify_prepared_hash(
    *, intent: dict[str, Any], prepared_command_hash: object, expires_at: object
) -> None:
    """Rebuild the canonical hash from CURRENT intent + expiry, timing-safe compare.

    Rejects a missing hash/expiry, an expired preview, and any mismatch (changed
    params, a hash for another action/environment, or a replay with changed
    parameters). The client-supplied hash is NEVER trusted — the payload is
    reconstructed here from current inputs + database state."""
    if not prepared_command_hash or not expires_at:
        raise OnboardingError(
            "prepared_command_hash and expires_at are required for this mutation"
        )
    try:
        exp = datetime.fromisoformat(str(expires_at))
    except ValueError:
        raise OnboardingError("expires_at is not a valid ISO-8601 timestamp") from None
    if exp.tzinfo is None:
        exp = exp.replace(tzinfo=timezone.utc)
    if datetime.now(timezone.utc) > exp:
        raise OnboardingError("prepared preview expired (re-run the *-plan command)")
    recomputed = _canonical_hash({**intent, "expires_at": str(expires_at)})
    if not hmac.compare_digest(recomputed, str(prepared_command_hash)):
        raise OnboardingError(
            "prepared_command_hash mismatch (changed params, wrong action/environment, "
            "or replay); re-run the *-plan command"
        )


# --------------------------------------------------------------------------- #
# Lighter account discovery (read-only) → AWAITING_LIGHTER_ACCOUNT
# --------------------------------------------------------------------------- #
def _default_account_transport(url: str, timeout: float) -> dict[str, Any]:
    import httpx

    resp = httpx.get(url, timeout=timeout)
    return {"status_code": resp.status_code, "json": resp.json()}


def lighter_account_status(
    *,
    public_address: str,
    transport: Optional[Callable[[str, float], dict[str, Any]]] = None,
    timeout: float = 8.0,
) -> dict[str, Any]:
    """Read-only Lighter testnet account discovery for ``public_address``.

    Calls ``GET /api/v1/accountsByL1Address``. When the venue returns code
    ``21100`` (account not found) the onboarding state is ``AWAITING_LIGHTER_ACCOUNT``;
    ``account_index``/``api_key_index`` stay null and ``next_free_api_key_index`` is
    only reported when an account exists. No mutation.
    """
    address = normalize_wallet_address(public_address)
    url = f"{LIGHTER_TESTNET_API_BASE}/api/v1/accountsByL1Address?l1_address={address}"
    fetch = transport or _default_account_transport
    now = datetime.now(timezone.utc).isoformat()
    base = {
        "address_masked": mask_address(address),
        "endpoint": "/api/v1/accountsByL1Address",
        "retrieved_at_utc": now,
        "account_exists": False,
        "account_index": None,
        "account_status": None,
        "registered_api_key_indexes": [],
        "next_free_api_key_index": None,
        "onboarding_state": AWAITING_LIGHTER_ACCOUNT,
    }
    try:
        result = fetch(url, timeout)
    except Exception as exc:  # noqa: BLE001 - network failure -> fail closed, unknown
        base["onboarding_state"] = AWAITING_LIGHTER_ACCOUNT
        base["error"] = f"account lookup unavailable: {type(exc).__name__}"
        return base

    body = result.get("json") if isinstance(result, dict) else None
    code = body.get("code") if isinstance(body, dict) else None
    if code == 21100:
        return base  # account-not-found -> AWAITING_LIGHTER_ACCOUNT
    if isinstance(body, dict) and (body.get("accounts") or body.get("sub_accounts")):
        accounts = body.get("accounts") or body.get("sub_accounts") or []
        indexes = sorted(
            {int(a["account_index"]) for a in accounts if "account_index" in a}
        )
        if indexes:
            base.update(
                account_exists=True,
                account_index=indexes[0],
                account_status="present",
                onboarding_state="ACCOUNT_PRESENT",
            )
            return base
    # Any other/unexpected response: stay fail-closed AWAITING (never fabricate).
    base["error"] = f"unrecognized account response (code={code})"
    return base


def is_awaiting_lighter_account(
    *,
    public_address: Optional[str],
    transport: Optional[Callable[[str, float], dict[str, Any]]] = None,
) -> bool:
    """True when no Lighter account exists yet for the owner address (fail-closed:
    also True when the address is missing or the lookup cannot confirm an account)."""
    if not public_address:
        return True
    return (
        lighter_account_status(public_address=public_address, transport=transport)[
            "onboarding_state"
        ]
        != "ACCOUNT_PRESENT"
    )


def assert_lighter_account_present(
    *,
    public_address: Optional[str],
    transport: Optional[Callable[[str, float], dict[str, Any]]] = None,
) -> None:
    """Fail closed with an explicit ``AWAITING_LIGHTER_ACCOUNT`` refusal (never a
    generic internal error) when no Lighter account exists for the owner."""
    if is_awaiting_lighter_account(public_address=public_address, transport=transport):
        raise OnboardingError(
            f"{AWAITING_LIGHTER_ACCOUNT}: no Lighter account exists for the owner "
            "address (accountsByL1Address 21100); provisioning, api-key generation, "
            "registration and submission are blocked until an account index exists"
        )


# --------------------------------------------------------------------------- #
# Service principal (non-human staging operator) — gated creation
# --------------------------------------------------------------------------- #
def _find_prior_audit(session: Session, action: str, idempotency_key: str):
    for event in session.exec(
        select(AuditEvent).where(AuditEvent.action == action)
    ).all():
        after = event.after or {}
        if after.get("idempotency_key") == idempotency_key:
            return after
    return None


def service_owner_creation_preview(
    *, environment: str, label: str = "Purp Staging Operator", idempotency_key: Optional[str] = None
) -> dict[str, Any]:
    _assert_testnet(environment)
    expires_at = _expiry()
    intent = _service_owner_intent(
        environment=environment, label=label, idempotency_key=idempotency_key
    )
    prepared_command_hash = _canonical_hash({**intent, "expires_at": expires_at})
    return {
        "action": SERVICE_OWNER_CREATE_ACTION,
        "environment": environment,
        "principal_type": "SERVICE",
        "service_label": label,
        "service_environment": environment,
        "can_login": False,
        "receives_frontend_sessions": False,
        "expected_rows": intent["expected_rows"],
        "idempotency_key": idempotency_key or "REQUIRED_AT_EXECUTION",
        "prepared_command_hash": prepared_command_hash,
        "expires_at": expires_at,
        "expiry_utc": expires_at,
        "executable": False,
        "requires_to_execute": (
            "create-service-owner --confirm --confirm-phrase CONFIRM-TESTNET-STAGING "
            "--approve --idempotency-key <key> --prepared-command-hash <hash> "
            "--expires-at <expires_at>"
        ),
        "mutation": False,
        "submission_enabled": False,
    }


def _active_service_principal(session: Session, label: str) -> Optional[User]:
    return session.exec(
        select(User).where(
            User.is_service_principal == True,  # noqa: E712
            User.service_label == label,
        )
    ).first()


def create_service_owner(
    session: Session,
    *,
    environment: str,
    idempotency_key: str,
    label: str = "Purp Staging Operator",
    confirm_phrase: object = None,
    approved: bool = False,
    prepared_command_hash: object = None,
    expires_at: object = None,
) -> dict[str, Any]:
    """Create ONE non-human ``SERVICE`` staging operator principal (gated).

    Fail-closed order: testnet-only, key/seed refusal, explicit ``approved``,
    exact ``confirm_phrase``, non-expired matching ``prepared_command_hash``.
    Idempotent per key AND per label (a prior service principal is replayed,
    never duplicated). The principal cannot authenticate (``is_service_principal``
    + non-signable synthetic address + the auth guard).
    """
    _assert_testnet(environment)
    if not idempotency_key or not str(idempotency_key).strip():
        raise OnboardingError("idempotency_key is required")
    reject_private_key_material(
        {"idempotency_key": idempotency_key, "label": label, "environment": environment}
    )
    if not approved:
        raise OnboardingError("service-owner creation requires explicit --approve")
    _require_confirm_phrase(environment, confirm_phrase)
    # Rebuild the canonical intent from CURRENT inputs and verify the operator's
    # prepared-command hash (timing-safe) + expiry before any write.
    _verify_prepared_hash(
        intent=_service_owner_intent(
            environment=environment, label=label, idempotency_key=idempotency_key
        ),
        prepared_command_hash=prepared_command_hash,
        expires_at=expires_at,
    )

    prior = _find_prior_audit(session, SERVICE_OWNER_CREATE_ACTION, idempotency_key)
    if prior is not None:
        return {**_svc_result(prior), "deduped": True, "mutation": False}
    existing = _active_service_principal(session, label)
    if existing is not None:
        return {**_svc_result_from_user(existing, environment), "deduped": True, "mutation": False}

    principal = User(
        wallet_address=f"{_SERVICE_WALLET_PREFIX}{environment}:{label}",
        display_name=label,
        principal_type="SERVICE",
        is_service_principal=True,
        service_label=label,
        service_environment=environment,
    )
    session.add(principal)
    session.flush()  # assign id
    record_audit_event(
        session,
        actor_id=_ACTOR_ID,
        actor_type="operator",
        action=SERVICE_OWNER_CREATE_ACTION,
        resource_type="service_principal",
        resource_id=str(principal.id),
        after={
            "environment": environment,
            "service_principal_id": principal.id,
            "service_label": label,
            "principal_type": "SERVICE",
            "can_login": False,
            "idempotency_key": idempotency_key,
        },
        outcome="success",
    )
    session.commit()
    session.refresh(principal)
    return {**_svc_result_from_user(principal, environment), "deduped": False, "mutation": True}


def _svc_result(after: dict[str, Any]) -> dict[str, Any]:
    return {
        "action": SERVICE_OWNER_CREATE_ACTION,
        "service_principal_id": after.get("service_principal_id"),
        "service_label": after.get("service_label"),
        "principal_type": "SERVICE",
        "can_login": False,
    }


def _svc_result_from_user(user: User, environment: str) -> dict[str, Any]:
    return {
        "action": SERVICE_OWNER_CREATE_ACTION,
        "environment": environment,
        "service_principal_id": user.id,
        "service_label": user.service_label,
        "principal_type": "SERVICE",
        "can_login": False,
    }


# --------------------------------------------------------------------------- #
# Application-controlled server-wallet association — gated
# --------------------------------------------------------------------------- #
def _auth_key_fingerprint() -> Optional[str]:
    from app.signer.privy.config import load_privy_config

    cfg = load_privy_config()
    if cfg is None:
        return None
    return hashlib.sha256(
        ("privy-auth-key-id/v1|" + cfg.authorization_key_id).encode("utf-8")
    ).hexdigest()[:12]


def _wallet_id_fingerprint(privy_wallet_id: str) -> str:
    return hashlib.sha256(
        ("privy-wallet-id/v1|" + privy_wallet_id).encode("utf-8")
    ).hexdigest()[:12]


def server_wallet_association_preview(
    *,
    environment: str,
    privy_wallet_id: str,
    wallet_address: str,
    service_principal_id: Optional[int] = None,
    idempotency_key: Optional[str] = None,
) -> dict[str, Any]:
    _assert_testnet(environment)
    address = normalize_wallet_address(wallet_address)
    expires_at = _expiry()
    intent = _association_intent(
        environment=environment,
        service_principal_id=service_principal_id,
        privy_wallet_id=privy_wallet_id,
        wallet_address=wallet_address,
        idempotency_key=idempotency_key,
    )
    prepared_command_hash = _canonical_hash({**intent, "expires_at": expires_at})
    return {
        "action": SERVER_WALLET_ASSOCIATE_ACTION,
        "environment": environment,
        "ownership_type": "APPLICATION_CONTROLLED",
        "service_principal_id": service_principal_id,
        "wallet_address_masked": mask_address(address),
        "privy_wallet_id_fingerprint": _wallet_id_fingerprint(privy_wallet_id),
        "authorization_key_fingerprint": _auth_key_fingerprint(),
        "expected_rows": intent["expected_rows"],
        "idempotency_key": idempotency_key or "REQUIRED_AT_EXECUTION",
        "prepared_command_hash": prepared_command_hash,
        "expires_at": expires_at,
        "expiry_utc": expires_at,
        "executable": False,
        "requires_to_execute": (
            "associate-server-wallet --confirm --confirm-phrase CONFIRM-TESTNET-STAGING "
            "--approve --idempotency-key <key> --prepared-command-hash <hash> "
            "--expires-at <expires_at>"
        ),
        "mutation": False,
        "submission_enabled": False,
    }


def associate_server_wallet(
    session: Session,
    *,
    environment: str,
    privy_wallet_id: str,
    wallet_address: str,
    service_principal_id: int,
    idempotency_key: str,
    confirm_phrase: object = None,
    approved: bool = False,
    prepared_command_hash: object = None,
    expires_at: object = None,
) -> dict[str, Any]:
    """Associate an APPLICATION_CONTROLLED server wallet to a service principal.

    Fail-closed: testnet-only, key/seed refusal, explicit ``approved`` + exact
    ``confirm_phrase`` + non-expired matching ``prepared_command_hash``. The
    service principal must exist and BE a service principal. Idempotent per key; a
    wallet already ACTIVE is replayed (never a duplicate/second active principal).
    No Privy user id is stored (APPLICATION_CONTROLLED coherence). Mainnet refused.
    """
    _assert_testnet(environment)
    if not idempotency_key or not str(idempotency_key).strip():
        raise OnboardingError("idempotency_key is required")
    reject_private_key_material(
        {
            "idempotency_key": idempotency_key,
            "privy_wallet_id": privy_wallet_id,
            "wallet_address": wallet_address,
            "environment": environment,
        }
    )
    if not approved:
        raise OnboardingError("server-wallet association requires explicit --approve")
    _require_confirm_phrase(environment, confirm_phrase)
    # Rebuild the canonical intent from CURRENT inputs (+ configured auth-key
    # fingerprint) and verify the prepared-command hash + expiry before any write.
    _verify_prepared_hash(
        intent=_association_intent(
            environment=environment,
            service_principal_id=service_principal_id,
            privy_wallet_id=privy_wallet_id,
            wallet_address=wallet_address,
            idempotency_key=idempotency_key,
        ),
        prepared_command_hash=prepared_command_hash,
        expires_at=expires_at,
    )
    address = normalize_wallet_address(wallet_address)

    principal = session.get(User, service_principal_id)
    if principal is None or not principal.is_service_principal:
        raise OnboardingError(
            "service_principal_id does not reference a SERVICE principal (fail closed)"
        )

    prior = _find_prior_audit(session, SERVER_WALLET_ASSOCIATE_ACTION, idempotency_key)
    if prior is not None:
        return {**prior, "deduped": True, "mutation": False}

    existing = session.exec(
        select(AgentPrivyWallet).where(
            AgentPrivyWallet.privy_wallet_id == privy_wallet_id,
            AgentPrivyWallet.environment == environment,
            AgentPrivyWallet.status == "ACTIVE",
        )
    ).first()
    if existing is not None:
        # Same wallet already ACTIVE — replay (a wallet cannot be attached to
        # multiple active principals).
        return {
            "action": SERVER_WALLET_ASSOCIATE_ACTION,
            "environment": environment,
            "ownership_type": existing.ownership_type,
            "service_principal_id": existing.user_id,
            "wallet_address_masked": mask_address(existing.wallet_address),
            "status": existing.status,
            "deduped": True,
            "mutation": False,
        }

    fingerprint = _auth_key_fingerprint()
    binding = AgentPrivyWallet(
        user_id=service_principal_id,
        agent_id=None,
        privy_user_id=None,
        privy_wallet_id=privy_wallet_id,
        wallet_address=address,
        chain_type="ethereum",
        environment=environment,
        policy_id="onboarding-server-wallet",
        authorization_model="application-controlled",
        ownership_type="APPLICATION_CONTROLLED",
        authorization_key_fingerprint=fingerprint,
        status="ACTIVE",
    )
    session.add(binding)
    record_audit_event(
        session,
        actor_id=_ACTOR_ID,
        actor_type="operator",
        action=SERVER_WALLET_ASSOCIATE_ACTION,
        resource_type="agent_privy_wallet",
        resource_id=str(service_principal_id),
        after={
            "environment": environment,
            "ownership_type": "APPLICATION_CONTROLLED",
            "service_principal_id": service_principal_id,
            "wallet_address_masked": mask_address(address),
            "privy_wallet_id_fingerprint": _wallet_id_fingerprint(privy_wallet_id),
            "authorization_key_fingerprint": fingerprint,
            "idempotency_key": idempotency_key,
            "status": "ACTIVE",
        },
        outcome="success",
    )
    session.commit()
    session.refresh(binding)
    return {
        "action": SERVER_WALLET_ASSOCIATE_ACTION,
        "environment": environment,
        "ownership_type": "APPLICATION_CONTROLLED",
        "service_principal_id": service_principal_id,
        "wallet_address_masked": mask_address(address),
        "authorization_key_fingerprint": fingerprint,
        "status": "ACTIVE",
        "deduped": False,
        "mutation": True,
    }


__all__ = [
    "AWAITING_LIGHTER_ACCOUNT",
    "SERVICE_OWNER_CREATE_ACTION",
    "SERVER_WALLET_ASSOCIATE_ACTION",
    "lighter_account_status",
    "is_awaiting_lighter_account",
    "assert_lighter_account_present",
    "service_owner_creation_preview",
    "create_service_owner",
    "server_wallet_association_preview",
    "associate_server_wallet",
]
