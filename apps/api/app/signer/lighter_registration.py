"""Official Lighter API-key REGISTRATION orchestration (Plan 6A / Plan 7).

This module wires the split-custody registration flow described in Plan 6:

  1. Discover the owner's Lighter account index from the L1 owner-wallet address
     (``accountsByL1Address``).
  2. Generate the Lighter-native API keypair ONLY inside the isolated signer — the
     keygen port returns the PUBLIC key + fingerprint; the private key never leaves
     the signer and is never received, stored, logged, or persisted here.
  3. Build the ``SignChangePubKey`` (change-pub-key) registration payload binding the
     chosen ``api_key_index`` to the new public key, pinned to the venue signing-domain
     ``chain_id`` for the environment (testnet 300 / mainnet 466324, endpoint_profile
     authoritative).
  4. Owner-sign the payload via the Privy owner-wallet port (SignChangePubKey needs the
     L1 key). The default owner-signer is fail-closed: without credentials the flow
     returns a typed ``OWNER_SIGNING_UNAVAILABLE`` state and NEVER submits.
  5. Submit the owner-signed registration to the venue via the submit port, returning
     the venue submission/tx id.
  6. Verify by polling ``apikeys?account_index=&api_key_index=``: success requires the
     venue-registered public key to equal the signer's public key. ``code:21109`` means
     "not yet registered" (surfaced as pending, never as success).
  7. Persist an ACTIVE / REGISTERED :class:`LighterApiKeyBinding` (public metadata only)
     via the binding state machine.

Rotation registers a NEW ``api_key_index`` for the same account and transitions the old
binding off ACTIVE. Revocation transitions a binding to REVOKED (owner-signed) and
verifies the key's absence from ``apikeys``.

Fail-closed and environment-gated. Testnet registration is permitted only when the
deployment is bound to ``lighter_environment == 'testnet'`` and the signing-domain
chain id resolves to 300. Mainnet registration is refused unless the deployment is
FULLY armed — ``environment == 'production'`` AND ``lighter_environment == 'mainnet'``
AND ``mainnet_registration_enabled`` AND the mainnet signing-domain chain id resolves
to 466324. This arming is deliberately SEPARATE from ``live_submission_enabled`` (the
order-execution switch), so a key can be registered before order submission is enabled.
Any unmet condition yields ``ENVIRONMENT_BLOCKED`` with a sanitized reason (environment
names + boolean arming state only). Missing credentials yield typed unavailable states,
never a fake success. The service exposes NO withdrawal / transfer / generic-sign
capability; the only operations it will ever declare for a registered key are create /
cancel / close (see :data:`REGISTRATION_ALLOWED_OPERATIONS`). Transport is injected via
ports; no chain id is hardcoded (endpoint_profile is authoritative).
"""
from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import datetime, timezone
from enum import StrEnum
from typing import Any, Optional, Protocol, runtime_checkable

from sqlmodel import Session

from app.venues.lighter.endpoint_profile import endpoint_profile

from .lighter_binding import assert_status_transition, resolve_lighter_api_key_binding
from .lighter_boundary import DENIED_OPERATIONS, SignerBoundaryError

logger = logging.getLogger(__name__)

# Verified signing-domain chain id per selectable environment (endpoint_profile is
# authoritative; these literals PIN the verified facts so a profile drift fails
# closed rather than silently changing which chain a key is registered on).
#   testnet 300 / mainnet 466324
_EXPECTED_SIGNING_CHAIN_ID = {"testnet": 300, "mainnet": 466324}


def _resolve_settings(settings: Optional[Any]) -> Any:
    """The injected settings, or the app config singleton (injectable for tests)."""
    if settings is not None:
        return settings
    from app.config import settings as app_settings

    return app_settings


def mainnet_registration_unmet_reasons(settings: Any) -> list[str]:
    """Return the list of UNMET mainnet-registration arming conditions (empty == armed).

    Registration arming is deliberately SEPARATE from ``live_submission_enabled`` so a
    key can be registered before order submission is enabled. Fail closed: any missing
    or odd settings attribute counts as unmet. Reasons carry only environment names,
    chain ids, and boolean arming state — never a credential.
    """
    reasons: list[str] = []
    if getattr(settings, "environment", "") != "production":
        reasons.append("deployment environment is not 'production'")
    if getattr(settings, "lighter_environment", "") != "mainnet":
        reasons.append("lighter_environment is not 'mainnet'")
    if not bool(getattr(settings, "mainnet_registration_enabled", False)):
        reasons.append("mainnet_registration_enabled is false")
    try:
        chain_id = endpoint_profile("mainnet").chain_id
    except ValueError as exc:
        reasons.append(str(exc))
    else:
        expected = _EXPECTED_SIGNING_CHAIN_ID["mainnet"]
        if chain_id != expected:
            reasons.append(
                f"mainnet signing-domain chain id {chain_id} is not the verified {expected}"
            )
    return reasons

# Venue AppErr code meaning "api key not (yet) registered for this slot".
API_KEY_NOT_REGISTERED_CODE = 21109

# The ONLY capabilities a registered Lighter API key may ever be declared for by this
# boundary. Withdrawal / transfer / api-key-management / generic-sign are never here.
REGISTRATION_ALLOWED_OPERATIONS = frozenset({"create_order", "cancel_order", "close_position"})

# Attribute/field name tokens that would indicate private key material leaked into a
# structure this service handles or persists. Used for the fail-closed self-audit.
_FORBIDDEN_KEY_TOKENS = (
    "private",
    "secret",
    "seed",
    "mnemonic",
    "privkey",
    "priv_key",
    "privatekey",
)


def assert_registration_operation(op: object) -> str:
    """Return the op string if it is in the create/cancel/close registration scope.

    Everything else — and every explicitly denied native SDK capability (withdraw,
    transfer, change_api_key, sign_bytes, ...) — raises fail-closed.
    """
    name = op.value if hasattr(op, "value") else op
    if not isinstance(name, str):
        raise SignerBoundaryError(f"registration operation {op!r} is not a valid operation name")
    if name in DENIED_OPERATIONS:
        raise SignerBoundaryError(f"operation {name!r} is explicitly denied by the registration boundary")
    if name not in REGISTRATION_ALLOWED_OPERATIONS:
        raise SignerBoundaryError(
            f"operation {name!r} is not in the registration scope (create/cancel/close only)"
        )
    return name


def _assert_public_only(fields: dict[str, object], *, label: str) -> None:
    """Fail-closed if any key/field name suggests private key material."""
    for key in fields:
        lowered = key.lower()
        for token in _FORBIDDEN_KEY_TOKENS:
            if token in lowered:
                raise SignerBoundaryError(
                    f"private key material is not permitted in {label!r} (offending field {key!r})"
                )


# --------------------------------------------------------------------------- #
# Typed outcome states
# --------------------------------------------------------------------------- #
class RegistrationState(StrEnum):
    ENVIRONMENT_BLOCKED = "ENVIRONMENT_BLOCKED"
    OWNER_ACCOUNT_NOT_FOUND = "OWNER_ACCOUNT_NOT_FOUND"
    KEYGEN_UNAVAILABLE = "KEYGEN_UNAVAILABLE"
    OWNER_SIGNING_UNAVAILABLE = "OWNER_SIGNING_UNAVAILABLE"
    SUBMISSION_UNAVAILABLE = "SUBMISSION_UNAVAILABLE"
    PENDING_VERIFICATION = "PENDING_VERIFICATION"
    VERIFICATION_MISMATCH = "VERIFICATION_MISMATCH"
    NO_ACTIVE_BINDING = "NO_ACTIVE_BINDING"
    ACTIVE = "ACTIVE"
    ROTATED = "ROTATED"
    REVOKED = "REVOKED"
    ERROR = "ERROR"


_SUCCESS_STATES = frozenset(
    {RegistrationState.ACTIVE, RegistrationState.ROTATED, RegistrationState.REVOKED}
)


@dataclass(frozen=True, slots=True)
class RegistrationResult:
    state: RegistrationState
    detail: str = ""
    account_index: Optional[int] = None
    api_key_index: Optional[int] = None
    public_key: Optional[str] = None
    public_key_fingerprint: Optional[str] = None
    submission_id: Optional[str] = None
    binding_id: Optional[int] = None

    def ok(self) -> bool:
        return self.state in _SUCCESS_STATES


@dataclass(frozen=True, slots=True)
class ChangePubKeyRequest:
    """The SignChangePubKey registration payload (owner-signed, chain-pinned).

    Public metadata only: it carries the NEW public key being registered, never a
    private key.
    """

    account_index: int
    api_key_index: int
    new_public_key: str
    chain_id: int
    nonce: int = 0
    operation: str = "change_pub_key"


# --------------------------------------------------------------------------- #
# Injected ports
# --------------------------------------------------------------------------- #
@runtime_checkable
class RegistrationReadPort(Protocol):
    """Public reads used to discover the owner account and verify registration."""

    async def accounts_by_l1_address(self, *, l1_address: str) -> list[int]: ...

    async def registered_public_key(
        self, *, account_index: int, api_key_index: int
    ) -> Optional[str]:
        """Registered public key for the slot, or ``None`` when absent / code 21109."""
        ...


@runtime_checkable
class ApiKeyGenPort(Protocol):
    """Generates the Lighter-native keypair INSIDE the signer; returns public only."""

    def generate_keypair(self) -> tuple[str, str]: ...  # (public_key, fingerprint)


@runtime_checkable
class OwnerSigningPort(Protocol):
    """Privy-custodied L1 owner wallet: owner-signs the api-key lifecycle payloads."""

    def is_available(self) -> bool: ...

    def sign_change_pub_key(
        self, *, agent_id: int, environment: str, request: ChangePubKeyRequest
    ) -> dict: ...

    def sign_revoke(
        self, *, agent_id: int, environment: str, account_index: int, api_key_index: int
    ) -> dict: ...


@runtime_checkable
class RegistrationSubmitPort(Protocol):
    """Submits the owner-signed registration/revocation to the venue."""

    def is_available(self) -> bool: ...

    def submit(
        self, *, agent_id: int, environment: str, operation: str, signed_tx: dict
    ) -> str: ...


# --------------------------------------------------------------------------- #
# Fail-closed default implementations (inert without credentials)
# --------------------------------------------------------------------------- #
class UnavailableRegistrationReads:
    async def accounts_by_l1_address(self, *, l1_address: str) -> list[int]:
        raise SignerBoundaryError("registration reads unavailable (fail closed)")

    async def registered_public_key(
        self, *, account_index: int, api_key_index: int
    ) -> Optional[str]:
        raise SignerBoundaryError("registration reads unavailable (fail closed)")


class UnavailableKeygen:
    def generate_keypair(self) -> tuple[str, str]:
        raise SignerBoundaryError("api-key keygen unavailable (fail closed)")


class FailClosedOwnerSigner:
    """Default owner signer: no credentials, so nothing can be owner-signed."""

    def is_available(self) -> bool:
        return False

    def sign_change_pub_key(
        self, *, agent_id: int, environment: str, request: ChangePubKeyRequest
    ) -> dict:
        raise SignerBoundaryError("Privy owner-wallet signing unavailable (fail closed)")

    def sign_revoke(
        self, *, agent_id: int, environment: str, account_index: int, api_key_index: int
    ) -> dict:
        raise SignerBoundaryError("Privy owner-wallet signing unavailable (fail closed)")


class SubmissionUnavailable:
    """Default submit port: registration submission disabled until wired."""

    def is_available(self) -> bool:
        return False

    def submit(
        self, *, agent_id: int, environment: str, operation: str, signed_tx: dict
    ) -> str:
        raise SignerBoundaryError("registration submission disabled (fail closed)")


# --------------------------------------------------------------------------- #
# Service
# --------------------------------------------------------------------------- #
class LighterRegistrationService:
    """Orchestrates owner-signed Lighter API-key registration / rotation / revocation.

    The service holds NO key material: keys are generated inside the signer (keygen
    port returns the public key only) and only public metadata is ever persisted.
    Every network capability is an injected port; nothing is hardcoded and no
    environment is read directly.
    """

    def __init__(
        self,
        *,
        reads: RegistrationReadPort,
        keygen: ApiKeyGenPort,
        owner_signer: OwnerSigningPort,
        submitter: RegistrationSubmitPort,
        signer_service_id: str = "purp-lighter-signer",
        verify_attempts: int = 5,
        settings: Optional[Any] = None,
    ) -> None:
        self._reads = reads
        self._keygen = keygen
        self._owner = owner_signer
        self._submit = submitter
        self._signer_service_id = signer_service_id
        self._verify_attempts = max(1, int(verify_attempts))
        # Deployment settings gate the environment guard (testnet binding / mainnet
        # arming). Default: the app config singleton; injectable for tests. The
        # attribute name carries no private-material token so it passes the audit.
        self._settings = _resolve_settings(settings)
        # Self-audit: the service must never hold an attribute that names private
        # key material. Any such field is a boundary violation and fails closed.
        _assert_public_only(self.__dict__, label="registration-service")

    # -- guards ------------------------------------------------------------- #
    def _guard_env(self, environment: str) -> Optional[RegistrationResult]:
        """Return a ``ENVIRONMENT_BLOCKED`` result if registration is refused, else None.

        Testnet is permitted only when the deployment is bound to
        ``lighter_environment == 'testnet'`` and the signing-domain chain id resolves
        to 300. Mainnet is permitted ONLY when every arming condition in
        :func:`mainnet_registration_unmet_reasons` is met. Any other environment string
        is refused. Reasons carry only environment names, chain ids, and boolean arming
        state.
        """
        if environment == "testnet":
            reasons: list[str] = []
            if getattr(self._settings, "lighter_environment", "") != "testnet":
                reasons.append("deployment lighter_environment is not 'testnet'")
            try:
                profile = endpoint_profile(environment)
            except ValueError as exc:
                return RegistrationResult(
                    RegistrationState.ENVIRONMENT_BLOCKED, detail=str(exc)
                )
            expected = _EXPECTED_SIGNING_CHAIN_ID["testnet"]
            if profile.chain_id != expected:
                reasons.append(
                    f"testnet signing-domain chain id {profile.chain_id} is not the "
                    f"verified {expected}"
                )
            if reasons:
                return RegistrationResult(
                    RegistrationState.ENVIRONMENT_BLOCKED,
                    detail="registration refused for environment 'testnet': "
                    + "; ".join(reasons),
                )
            return None
        if environment == "mainnet":
            reasons = mainnet_registration_unmet_reasons(self._settings)
            if reasons:
                return RegistrationResult(
                    RegistrationState.ENVIRONMENT_BLOCKED,
                    detail="registration refused for environment 'mainnet': "
                    + "; ".join(reasons),
                )
            return None
        return RegistrationResult(
            RegistrationState.ENVIRONMENT_BLOCKED,
            detail=f"registration refused unknown environment {environment!r} "
            "(expected 'testnet' or 'mainnet')",
        )

    # -- public API --------------------------------------------------------- #
    async def register(
        self,
        session: Session,
        *,
        agent_id: int,
        environment: str,
        owner_l1_address: str,
        api_key_index: int,
        user_id: Optional[int] = None,
    ) -> RegistrationResult:
        """Discover → keygen → build → owner-sign → submit → verify → persist ACTIVE."""
        blocked = self._guard_env(environment)
        if blocked is not None:
            return blocked

        # 1) Discover the owner's Lighter account index from the L1 owner address.
        indices = await self._reads.accounts_by_l1_address(l1_address=owner_l1_address)
        if not indices:
            return RegistrationResult(
                RegistrationState.OWNER_ACCOUNT_NOT_FOUND,
                detail="no Lighter account found for owner L1 address",
            )
        account_index = int(indices[0])

        return await self._run_registration(
            session,
            agent_id=agent_id,
            environment=environment,
            account_index=account_index,
            api_key_index=api_key_index,
            user_id=user_id,
        )

    async def rotate(
        self,
        session: Session,
        *,
        agent_id: int,
        environment: str,
        new_api_key_index: int,
        user_id: Optional[int] = None,
    ) -> RegistrationResult:
        """Register a NEW api_key_index for the same account, retire the old binding."""
        blocked = self._guard_env(environment)
        if blocked is not None:
            return blocked

        current = resolve_lighter_api_key_binding(
            session, agent_id=agent_id, environment=environment
        )
        if current is None:
            return RegistrationResult(
                RegistrationState.NO_ACTIVE_BINDING,
                detail="no ACTIVE binding to rotate",
            )

        account_index = current.lighter_account_index
        old_api_key_index = current.api_key_index
        # Move the old binding off ACTIVE first so the partial-unique ACTIVE slot is
        # free for the incoming key (ROTATING coexists with the new ACTIVE row).
        assert_status_transition(current.status, "ROTATING")
        current.status = "ROTATING"
        current.updated_at = _utcnow()
        session.add(current)
        session.flush()

        result = await self._run_registration(
            session,
            agent_id=agent_id,
            environment=environment,
            account_index=account_index,
            api_key_index=new_api_key_index,
            user_id=user_id if user_id is not None else current.user_id,
        )
        if result.state is not RegistrationState.ACTIVE:
            # Leave the old binding in ROTATING (a retry/repair path owns recovery);
            # never report success and never leave two ACTIVE bindings.
            session.commit()
            return result

        # Retire the old key: ROTATING -> REVOKED.
        assert_status_transition(current.status, "REVOKED")
        current.status = "REVOKED"
        current.registration_status = "REVOKED"
        current.revoked_at = _utcnow()
        current.updated_at = _utcnow()
        session.add(current)
        session.commit()

        logger.info(
            "lighter api-key rotated agent=%s env=%s account=%s old_index=%s new_index=%s",
            agent_id,
            environment,
            account_index,
            old_api_key_index,
            new_api_key_index,
        )
        return RegistrationResult(
            RegistrationState.ROTATED,
            detail="rotated to new api_key_index",
            account_index=result.account_index,
            api_key_index=result.api_key_index,
            public_key=result.public_key,
            public_key_fingerprint=result.public_key_fingerprint,
            submission_id=result.submission_id,
            binding_id=result.binding_id,
        )

    async def revoke(
        self,
        session: Session,
        *,
        agent_id: int,
        environment: str,
    ) -> RegistrationResult:
        """Owner-sign a revocation, submit it, and confirm the key's absence."""
        blocked = self._guard_env(environment)
        if blocked is not None:
            return blocked

        binding = resolve_lighter_api_key_binding(
            session, agent_id=agent_id, environment=environment
        )
        if binding is None:
            return RegistrationResult(
                RegistrationState.NO_ACTIVE_BINDING,
                detail="no ACTIVE binding to revoke",
            )

        if not self._owner.is_available():
            return RegistrationResult(
                RegistrationState.OWNER_SIGNING_UNAVAILABLE,
                detail="Privy owner-wallet signing unavailable; revocation not attempted",
                account_index=binding.lighter_account_index,
                api_key_index=binding.api_key_index,
            )
        try:
            signed = self._owner.sign_revoke(
                agent_id=agent_id,
                environment=environment,
                account_index=binding.lighter_account_index,
                api_key_index=binding.api_key_index,
            )
        except SignerBoundaryError as exc:
            return RegistrationResult(
                RegistrationState.OWNER_SIGNING_UNAVAILABLE, detail=str(exc)
            )

        if not self._submit.is_available():
            return RegistrationResult(
                RegistrationState.SUBMISSION_UNAVAILABLE,
                detail="registration submission disabled; revocation not submitted",
            )
        try:
            submission_id = self._submit.submit(
                agent_id=agent_id,
                environment=environment,
                operation="revoke_api_key",
                signed_tx=signed,
            )
        except SignerBoundaryError as exc:
            return RegistrationResult(
                RegistrationState.SUBMISSION_UNAVAILABLE, detail=str(exc)
            )

        # Verify the key is absent from apikeys before recording REVOKED.
        absent = await self._verify_absent(
            account_index=binding.lighter_account_index,
            api_key_index=binding.api_key_index,
        )
        if not absent:
            return RegistrationResult(
                RegistrationState.PENDING_VERIFICATION,
                detail="revocation submitted; key still present at venue",
                account_index=binding.lighter_account_index,
                api_key_index=binding.api_key_index,
                submission_id=submission_id,
            )

        assert_status_transition(binding.status, "REVOKED")
        binding.status = "REVOKED"
        binding.registration_status = "REVOKED"
        binding.revoked_at = _utcnow()
        binding.updated_at = _utcnow()
        session.add(binding)
        session.commit()

        logger.info(
            "lighter api-key revoked agent=%s env=%s account=%s api_key_index=%s",
            agent_id,
            environment,
            binding.lighter_account_index,
            binding.api_key_index,
        )
        return RegistrationResult(
            RegistrationState.REVOKED,
            detail="revoked and confirmed absent",
            account_index=binding.lighter_account_index,
            api_key_index=binding.api_key_index,
            submission_id=submission_id,
            binding_id=binding.id,
        )

    # -- internals ---------------------------------------------------------- #
    async def _run_registration(
        self,
        session: Session,
        *,
        agent_id: int,
        environment: str,
        account_index: int,
        api_key_index: int,
        user_id: Optional[int],
    ) -> RegistrationResult:
        profile = endpoint_profile(environment)  # chain_id pinned per environment

        # 2) Generate the keypair inside the signer; only (public_key, fingerprint)
        #    cross the boundary. The private key never reaches this process.
        try:
            keypair = self._keygen.generate_keypair()
        except SignerBoundaryError as exc:
            return RegistrationResult(RegistrationState.KEYGEN_UNAVAILABLE, detail=str(exc))
        if not (isinstance(keypair, tuple) and len(keypair) == 2):
            # A keygen that returns anything beyond (public, fingerprint) could be
            # leaking a private key — refuse it.
            raise SignerBoundaryError(
                "keygen must return exactly (public_key, fingerprint); refusing extra material"
            )
        public_key, fingerprint = keypair
        _assert_public_only(
            {"public_key": public_key, "public_key_fingerprint": fingerprint},
            label="keygen-result",
        )

        # 3) Build the SignChangePubKey registration payload (chain-pinned).
        request = ChangePubKeyRequest(
            account_index=account_index,
            api_key_index=api_key_index,
            new_public_key=public_key,
            chain_id=profile.chain_id,
        )

        # 4) Owner-sign. Fail-closed without credentials; NEVER submit in that case.
        if not self._owner.is_available():
            return RegistrationResult(
                RegistrationState.OWNER_SIGNING_UNAVAILABLE,
                detail="Privy owner-wallet signing unavailable; registration not attempted",
                account_index=account_index,
                api_key_index=api_key_index,
                public_key=public_key,
                public_key_fingerprint=fingerprint,
            )
        try:
            signed = self._owner.sign_change_pub_key(
                agent_id=agent_id, environment=environment, request=request
            )
        except SignerBoundaryError as exc:
            return RegistrationResult(
                RegistrationState.OWNER_SIGNING_UNAVAILABLE, detail=str(exc)
            )

        # 5) Submit the owner-signed registration.
        if not self._submit.is_available():
            return RegistrationResult(
                RegistrationState.SUBMISSION_UNAVAILABLE,
                detail="registration submission disabled",
                account_index=account_index,
                api_key_index=api_key_index,
            )
        try:
            submission_id = self._submit.submit(
                agent_id=agent_id,
                environment=environment,
                operation="change_pub_key",
                signed_tx=signed,
            )
        except SignerBoundaryError as exc:
            return RegistrationResult(
                RegistrationState.SUBMISSION_UNAVAILABLE, detail=str(exc)
            )

        # 6) Verify: the registered public key must equal the signer's public key.
        venue_public_key = await self._verify_registered(
            account_index=account_index, api_key_index=api_key_index
        )
        if venue_public_key is None:
            return RegistrationResult(
                RegistrationState.PENDING_VERIFICATION,
                detail=f"registration submitted; not yet registered (code {API_KEY_NOT_REGISTERED_CODE})",
                account_index=account_index,
                api_key_index=api_key_index,
                public_key=public_key,
                public_key_fingerprint=fingerprint,
                submission_id=submission_id,
            )
        if venue_public_key != public_key:
            return RegistrationResult(
                RegistrationState.VERIFICATION_MISMATCH,
                detail="venue-registered public key does not match signer public key",
                account_index=account_index,
                api_key_index=api_key_index,
                public_key=public_key,
                public_key_fingerprint=fingerprint,
                submission_id=submission_id,
            )

        # 7) Persist an ACTIVE / REGISTERED binding (public metadata ONLY).
        binding = self._persist_active(
            session,
            agent_id=agent_id,
            environment=environment,
            account_index=account_index,
            api_key_index=api_key_index,
            public_key=public_key,
            fingerprint=fingerprint,
            user_id=user_id,
        )
        logger.info(
            "lighter api-key registered agent=%s env=%s account=%s api_key_index=%s submission=%s",
            agent_id,
            environment,
            account_index,
            api_key_index,
            submission_id,
        )
        return RegistrationResult(
            RegistrationState.ACTIVE,
            detail="registered and verified",
            account_index=account_index,
            api_key_index=api_key_index,
            public_key=public_key,
            public_key_fingerprint=fingerprint,
            submission_id=submission_id,
            binding_id=binding.id,
        )

    async def _verify_registered(
        self, *, account_index: int, api_key_index: int
    ) -> Optional[str]:
        """Poll apikeys; return the registered public key, or None (code 21109/absent)."""
        for _ in range(self._verify_attempts):
            pk = await self._reads.registered_public_key(
                account_index=account_index, api_key_index=api_key_index
            )
            if pk is not None:
                return pk
        return None

    async def _verify_absent(self, *, account_index: int, api_key_index: int) -> bool:
        """Return True once apikeys reports the slot absent (code 21109 / None)."""
        for _ in range(self._verify_attempts):
            pk = await self._reads.registered_public_key(
                account_index=account_index, api_key_index=api_key_index
            )
            if pk is None:
                return True
        return False

    def _persist_active(
        self,
        session: Session,
        *,
        agent_id: int,
        environment: str,
        account_index: int,
        api_key_index: int,
        public_key: str,
        fingerprint: str,
        user_id: Optional[int],
    ):
        from app.v1.models import LighterApiKeyBinding  # local import avoids cycles

        now = _utcnow()
        fields = dict(
            user_id=user_id,
            agent_id=agent_id,
            environment=environment,
            lighter_account_index=account_index,
            lighter_subaccount_index=0,
            api_key_index=api_key_index,
            public_key=public_key,
            public_key_fingerprint=fingerprint,
            signer_service_id=self._signer_service_id,
            registration_status="REGISTERED",
            status="ACTIVE",
            registered_at=now,
            last_verified_at=now,
        )
        # Final guard: only public metadata may ever be persisted.
        _assert_public_only(fields, label="binding-row")
        binding = LighterApiKeyBinding(**fields)
        session.add(binding)
        session.commit()
        session.refresh(binding)
        return binding


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


__all__ = [
    "API_KEY_NOT_REGISTERED_CODE",
    "REGISTRATION_ALLOWED_OPERATIONS",
    "mainnet_registration_unmet_reasons",
    "assert_registration_operation",
    "RegistrationState",
    "RegistrationResult",
    "ChangePubKeyRequest",
    "RegistrationReadPort",
    "ApiKeyGenPort",
    "OwnerSigningPort",
    "RegistrationSubmitPort",
    "UnavailableRegistrationReads",
    "UnavailableKeygen",
    "FailClosedOwnerSigner",
    "SubmissionUnavailable",
    "LighterRegistrationService",
]
