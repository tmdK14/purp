"""Production adapters for the Plan 6A registration ports (§5).

These are the REAL read/sign/keygen/submit adapters that connect the already-tested
:class:`~app.signer.lighter_registration.LighterRegistrationService` orchestration to
concrete transports. Every network / signer capability is still an injected port, so
the offline tests drive them with mocked httpx / fake owner-wallet + signer backends.

Boundary invariants enforced here (fail-closed, environment-gated):

* Owner-signing pins the Robinhood-Chain **L1 chain id** and the Lighter
  **signing-domain chain id** for the environment: testnet 46630 / 300, mainnet
  4663 / 466324 (``robinhood_chain`` / ``endpoint_profile`` authoritative).
* Testnet is refused unless the environment resolves cleanly; **mainnet is refused
  unless the deployment is FULLY armed** — the same arming as the registration
  service (``environment == 'production'`` AND ``lighter_environment == 'mainnet'``
  AND ``mainnet_registration_enabled`` AND the verified mainnet signing chain id)
  PLUS an operator-supplied mainnet L1 RPC URL (``robinhood_chain('mainnet')`` fails
  closed when it is blank).
* Only the ``change_pub_key`` / ``revoke_api_key`` owner operations are signable — any
  arbitrary / denied SDK operation is rejected before the owner wallet is touched.
* The wallet private key is NEVER exported (the Privy owner-wallet port has no export
  method and we never request one), and every structure produced here is self-audited
  so no private-key-shaped field can escape.
* Keygen returns ONLY ``(public_key, fingerprint)``; the API private key stays inside
  the isolated signer and is asserted never to cross the boundary.
"""
from __future__ import annotations

import re
from typing import Any, Optional, Protocol, runtime_checkable

from app.venues.chain_config import robinhood_chain
from app.venues.lighter.client import LighterReadClient
from app.venues.lighter.endpoint_profile import endpoint_profile
from app.venues.lighter.errors import LighterError

from .lighter_boundary import DENIED_OPERATIONS, PrivyOwnerWalletPort, SignerBoundaryError
from .lighter_changepubkey import external_sign_change_pub_key
from .lighter_registration import (
    API_KEY_NOT_REGISTERED_CODE,
    ApiKeyGenPort,
    ChangePubKeyRequest,
    OwnerSigningPort,
    RegistrationReadPort,
    RegistrationSubmitPort,
    mainnet_registration_unmet_reasons,
)
from .privy.client import PrivyClientPort

# Verified Robinhood-Chain L1 chain id the owner-wallet transaction MUST be pinned to,
# per environment (robinhood_chain is authoritative; these PIN the verified facts so a
# drift fails closed). testnet 46630 / mainnet 4663.
_EXPECTED_L1_CHAIN_ID = {"testnet": 46630, "mainnet": 4663}
# Verified Lighter signing-domain chain id per environment (endpoint_profile is
# authoritative). testnet 300 / mainnet 466324.
_EXPECTED_SIGNING_CHAIN_ID = {"testnet": 300, "mainnet": 466324}

# The only owner-signed api-key lifecycle operations this boundary will ever sign.
_CHANGE_PUB_KEY = "change_pub_key"
_REVOKE_API_KEY = "revoke_api_key"
_REGISTRATION_OPERATIONS = frozenset({_CHANGE_PUB_KEY, _REVOKE_API_KEY})

# Venue AppErr account-scoped codes that mean "no such account" for a lookup.
_ACCOUNT_NOT_FOUND_CODES = frozenset({21100, 21102, 21103, 21107})

# Field/attribute name tokens that would indicate private key material leaked into a
# structure this module produces. Mirrors the service's fail-closed self-audit.
_FORBIDDEN_KEY_TOKENS = (
    "private",
    "secret",
    "seed",
    "mnemonic",
    "privkey",
    "priv_key",
    "privatekey",
    "export",
)

_CODE_PREFIX = re.compile(r"\s*\[(\d+)\]")


def _apperr_code(exc: Exception) -> Optional[int]:
    """Best-effort AppErr code from a typed Lighter error (attribute or ``[code]``)."""
    code = getattr(exc, "code", None)
    if code is not None:
        try:
            return int(code)
        except (TypeError, ValueError):
            pass
    match = _CODE_PREFIX.match(str(exc))
    return int(match.group(1)) if match else None


def _assert_no_private_material(obj: Any, *, label: str) -> None:
    """Fail-closed if any key OR string value suggests private key material."""
    if isinstance(obj, dict):
        for key, value in obj.items():
            lowered = str(key).lower()
            for token in _FORBIDDEN_KEY_TOKENS:
                if token in lowered:
                    raise SignerBoundaryError(
                        f"private key material is not permitted in {label!r} "
                        f"(offending field {key!r})"
                    )
            _assert_no_private_material(value, label=label)
    elif isinstance(obj, (list, tuple)):
        for item in obj:
            _assert_no_private_material(item, label=label)
    elif isinstance(obj, str):
        lowered = obj.lower()
        for token in ("private key", "privatekey", "mnemonic", "priv_key"):
            if token in lowered:
                raise SignerBoundaryError(
                    f"private key material is not permitted in {label!r}"
                )


def mask_address(value: object) -> str:
    """Return a sanitized, non-reversible preview of an address / identifier.

    ``0x581f62…d834`` — first 6 + last 4 hex chars for a 0x-address, so neither the
    full address nor its interior ever appears in a preview/log.
    """
    if not isinstance(value, str) or not value:
        return "…"
    if value.startswith("0x") and len(value) > 12:
        return f"{value[:6]}…{value[-4:]}"
    if len(value) > 8:
        return f"{value[:4]}…{value[-4:]}"
    return "…"


# --------------------------------------------------------------------------- #
# 1) Read adapter over the typed Lighter read client
# --------------------------------------------------------------------------- #
@runtime_checkable
class _ReadAuthLike(Protocol):
    def read_token(self, *, account_index: int, api_key_index: int) -> str: ...


class HttpRegistrationReadAdapter(RegistrationReadPort):
    """Real :class:`RegistrationReadPort` over :class:`LighterReadClient`.

    ``accounts_by_l1_address`` → GET ``accountsByL1Address?l1_address=`` parsed to the
    owner's sub-account indices. ``registered_public_key`` → GET
    ``apikeys?account_index=&api_key_index=`` returning the registered public key, or
    ``None`` when the venue reports code ``21109`` (slot not registered).
    """

    def __init__(
        self,
        *,
        client: LighterReadClient,
        read_auth: Optional[_ReadAuthLike] = None,
        read_api_key_index: int = 2,
    ) -> None:
        self._client = client
        self._read_auth = read_auth
        self._read_api_key_index = read_api_key_index

    def _token(self, account_index: int) -> Optional[str]:
        if self._read_auth is None:
            return None
        return self._read_auth.read_token(
            account_index=account_index, api_key_index=self._read_api_key_index
        )

    async def accounts_by_l1_address(self, *, l1_address: str) -> list[int]:
        try:
            body = await self._client.get(
                "accountsByL1Address", params={"l1_address": l1_address}
            )
        except LighterError as exc:
            if _apperr_code(exc) in _ACCOUNT_NOT_FOUND_CODES:
                return []  # owner has no Lighter account (surfaced as not-found)
            raise
        return _parse_sub_account_indices(body)

    async def registered_public_key(
        self, *, account_index: int, api_key_index: int
    ) -> Optional[str]:
        try:
            body = await self._client.get(
                "apikeys",
                params={"account_index": account_index, "api_key_index": api_key_index},
                auth_token=self._token(account_index),
            )
        except LighterError as exc:
            # code 21109 == "api key not (yet) registered for this slot" -> None.
            if _apperr_code(exc) == API_KEY_NOT_REGISTERED_CODE:
                return None
            raise
        return _parse_registered_public_key(body, api_key_index=api_key_index)


def _parse_sub_account_indices(body: dict) -> list[int]:
    """Extract sub-account indices from an ``accountsByL1Address`` response."""
    rows = body.get("sub_accounts")
    if rows is None:
        rows = body.get("accounts")
    if not rows:
        return []
    indices: list[int] = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        raw = row.get("index")
        if raw is None:
            raw = row.get("account_index")
        if raw is None:
            raw = row.get("sub_account_index")
        if raw is not None:
            indices.append(int(raw))
    return indices


def _parse_registered_public_key(body: dict, *, api_key_index: int) -> Optional[str]:
    """Extract the registered public key for ``api_key_index`` (or ``None``)."""
    rows = body.get("api_keys")
    if rows is None:
        rows = body.get("apikeys")
    if rows:
        for row in rows:
            if not isinstance(row, dict):
                continue
            idx = row.get("api_key_index")
            if idx is not None and int(idx) != api_key_index:
                continue
            pk = row.get("public_key") or row.get("pubkey")
            return str(pk) if pk else None
    pk = body.get("public_key")
    return str(pk) if pk else None


# --------------------------------------------------------------------------- #
# 2) Privy owner-wallet signing adapter
# --------------------------------------------------------------------------- #
class PrivyOwnerSigningAdapter(OwnerSigningPort):
    """Real :class:`OwnerSigningPort` over the Privy owner-wallet port.

    Fail-closed and environment-gated. Testnet owner-signing pins the L1 chain id 46630
    and signing-domain chain id 300. Mainnet owner-signing pins 4663 / 466324 but is
    refused unless the deployment is FULLY armed (same arming as the registration
    service) AND an operator-supplied mainnet L1 RPC URL is configured. Only the
    ``change_pub_key`` / ``revoke_api_key`` operations are signable; any arbitrary/denied
    operation is rejected before the wallet is touched. The wallet private key is never
    exported and the returned intent is sanitized (masked).
    """

    def __init__(
        self,
        *,
        owner_wallet: PrivyOwnerWalletPort,
        settings: Optional[Any] = None,
    ) -> None:
        self._owner = owner_wallet
        # Deployment settings gate mainnet arming + the operator-supplied L1 RPC URL.
        # None defers to the app config singleton (resolved lazily, only when needed).
        self._settings = settings

    def is_available(self) -> bool:
        try:
            return bool(self._owner.is_available())
        except Exception:  # noqa: BLE001 - a broken port is treated as unavailable
            return False

    def _resolve_settings(self) -> Any:
        if self._settings is not None:
            return self._settings
        from app.config import settings

        return settings

    def _guard_chain(
        self, environment: str, *, signing_chain_id: Optional[int]
    ) -> int:
        """Pin the L1 + signing-domain chain ids for ``environment``; return the L1 id.

        Mainnet additionally requires the full registration arming (see
        :func:`mainnet_registration_unmet_reasons`) plus an operator-supplied mainnet
        L1 RPC URL — ``robinhood_chain('mainnet')`` fails closed when it is blank.
        ``signing_chain_id`` is the request's pinned signing-domain chain id to match
        (``None`` for revoke, which carries no signing-domain payload). Raises
        :class:`SignerBoundaryError` with a sanitized reason on any mismatch.
        """
        if environment not in _EXPECTED_L1_CHAIN_ID:
            raise SignerBoundaryError(
                f"owner-signing refused unknown environment {environment!r} "
                "(expected 'testnet' or 'mainnet')"
            )
        if environment == "mainnet":
            reasons = mainnet_registration_unmet_reasons(self._resolve_settings())
            if reasons:
                raise SignerBoundaryError(
                    "owner-signing refused for environment 'mainnet': "
                    + "; ".join(reasons)
                )
        try:
            # testnet ignores settings; mainnet requires settings.mainnet_l1_rpc_url.
            l1 = robinhood_chain(environment, settings=self._resolve_settings())
        except ValueError as exc:
            raise SignerBoundaryError(str(exc)) from exc
        expected_l1 = _EXPECTED_L1_CHAIN_ID[environment]
        if l1.chain_id != expected_l1:
            raise SignerBoundaryError(
                f"refusing owner-signing on L1 chain id {l1.chain_id}; "
                f"expected Robinhood-Chain {environment} {expected_l1}"
            )
        expected_signing = endpoint_profile(environment).chain_id
        if expected_signing != _EXPECTED_SIGNING_CHAIN_ID[environment]:
            raise SignerBoundaryError(
                f"refusing unexpected signing-domain chain id {expected_signing} "
                f"for environment {environment!r}"
            )
        if signing_chain_id is not None and signing_chain_id != expected_signing:
            raise SignerBoundaryError(
                f"change_pub_key chain id {signing_chain_id} does not match the "
                f"verified signing-domain chain id {expected_signing}"
            )
        return l1.chain_id

    def _guard_available(self) -> None:
        if not self.is_available():
            raise SignerBoundaryError(
                "Privy owner-wallet signing unavailable (fail closed)"
            )

    def sign_change_pub_key(
        self, *, agent_id: int, environment: str, request: ChangePubKeyRequest
    ) -> dict:
        self._guard_available()
        if not isinstance(request, ChangePubKeyRequest):
            raise SignerBoundaryError(
                "owner-signing accepts only a ChangePubKeyRequest; refusing arbitrary tx"
            )
        # Reject any op that is not the single allowed change_pub_key registration op.
        if request.operation in DENIED_OPERATIONS or request.operation != _CHANGE_PUB_KEY:
            raise SignerBoundaryError(
                f"operation {request.operation!r} is not owner-signable "
                "(only change_pub_key)"
            )
        l1_chain_id = self._guard_chain(
            environment, signing_chain_id=request.chain_id
        )

        owner_ref = self._owner.register_api_key(
            agent_id=agent_id,
            environment=environment,
            public_key=request.new_public_key,
        )
        preview = self._intent_preview(
            environment=environment,
            operation=_CHANGE_PUB_KEY,
            account_index=request.account_index,
            api_key_index=request.api_key_index,
            new_public_key=request.new_public_key,
            l1_chain_id=l1_chain_id,
            signing_domain_chain_id=request.chain_id,
        )
        signed_tx = {
            "operation": _CHANGE_PUB_KEY,
            "owner_ref": owner_ref,
            "account_index": request.account_index,
            "api_key_index": request.api_key_index,
            "new_public_key": request.new_public_key,
            "signing_domain_chain_id": request.chain_id,
            "l1_chain_id": l1_chain_id,
            "intent_preview": preview,
        }
        _assert_no_private_material(signed_tx, label="owner-signed-change-pub-key")
        return signed_tx

    def sign_revoke(
        self, *, agent_id: int, environment: str, account_index: int, api_key_index: int
    ) -> dict:
        self._guard_available()
        # Revoke has no signing-domain payload; still pin the L1 + signing chain for env.
        l1_chain_id = self._guard_chain(environment, signing_chain_id=None)
        signing_domain_chain_id = endpoint_profile(environment).chain_id
        owner_ref = self._owner.revoke_api_key(
            agent_id=agent_id, environment=environment, api_key_index=api_key_index
        )
        preview = self._intent_preview(
            environment=environment,
            operation=_REVOKE_API_KEY,
            account_index=account_index,
            api_key_index=api_key_index,
            new_public_key=None,
            l1_chain_id=l1_chain_id,
            signing_domain_chain_id=signing_domain_chain_id,
        )
        signed_tx = {
            "operation": _REVOKE_API_KEY,
            "owner_ref": owner_ref,
            "account_index": account_index,
            "api_key_index": api_key_index,
            "l1_chain_id": l1_chain_id,
            "intent_preview": preview,
        }
        _assert_no_private_material(signed_tx, label="owner-signed-revoke")
        return signed_tx

    def _intent_preview(
        self,
        *,
        environment: str,
        operation: str,
        account_index: int,
        api_key_index: int,
        new_public_key: Optional[str],
        l1_chain_id: int,
        signing_domain_chain_id: int,
    ) -> dict:
        """A SANITIZED transaction-intent preview (masked addresses, no key material)."""
        try:
            owner_address = self._owner.owner_address(
                agent_id=0, environment=environment
            )
        except Exception:  # noqa: BLE001 - preview must never fail on a masked field
            owner_address = None
        preview = {
            "environment": environment,
            "operation": operation,
            "l1_chain_id": l1_chain_id,
            "signing_domain_chain_id": signing_domain_chain_id,
            "account_index": account_index,
            "api_key_index": api_key_index,
            "owner_address_masked": mask_address(owner_address) if owner_address else "…",
            # The public key is public metadata; still mask it for a compact preview.
            "new_public_key_masked": (
                mask_address(new_public_key) if new_public_key else None
            ),
        }
        _assert_no_private_material(preview, label="owner-intent-preview")
        return preview


# --------------------------------------------------------------------------- #
# 2b) Concrete Privy owner-wallet backend: REAL external ChangePubKey signing
# --------------------------------------------------------------------------- #
def _privy_sig_to_bytes(signature: str) -> bytes:
    """Decode a Privy ``secp256k1_sign`` 0x-hex signature into 65 raw bytes."""
    if not isinstance(signature, str) or not signature:
        raise SignerBoundaryError("owner signer returned no signature (fail closed)")
    hex_body = signature[2:] if signature.lower().startswith("0x") else signature
    try:
        raw = bytes.fromhex(hex_body)
    except ValueError as exc:
        raise SignerBoundaryError("owner signature is not valid hex") from exc
    if len(raw) != 65:
        raise SignerBoundaryError(
            "owner signature must be 65 bytes (r||s||v); refusing malformed signature"
        )
    return raw


@runtime_checkable
class ChangePubKeyPayloadSource(Protocol):
    """Source of the ChangePubKey registration payload, built INSIDE the signer.

    ``fetch_payload`` returns ``(tx_type, tx_info_json_str, message_to_sign)`` built by
    the isolated signer bound to its OWN custodied key. It takes no public key, so a
    caller can never inject someone else's key for registration.
    """

    def fetch_payload(self) -> tuple[int, str, str]: ...


class _RefusingChangePubKeyPayloadSource:
    """Fail-closed default payload source: refuses to build a payload locally.

    The registration payload MUST originate from the isolated signer (bound to the real
    custodied key). With no payload source injected, this refuses rather than silently
    building from a locally generated throwaway key (which the venue rejects and which
    breaks the split-custody property).
    """

    def fetch_payload(self) -> tuple[int, str, str]:
        raise SignerBoundaryError(
            "no ChangePubKey payload source configured; the registration payload must "
            "be built inside the isolated signer against its own custodied key "
            "(fail closed)"
        )


class PrivyChangePubKeyOwnerWallet(PrivyOwnerWalletPort):
    """REAL :class:`PrivyOwnerWalletPort` that owner-signs ChangePubKey externally.

    The L1 owner signature is delegated to :class:`PrivyClientPort.sign_hash` — a RAW
    secp256k1 signature over the EIP-191 digest we compute ourselves via
    :func:`~app.signer.lighter_changepubkey.external_sign_change_pub_key`. The
    registration PAYLOAD (tx_type, tx_info, message_to_sign) is NOT built here: it is
    fetched from the injected ``payload_backend`` — the isolated signer's
    ``/v1/change-pub-key-payload`` endpoint, bound to the REAL custodied key being
    registered. The wallet private key is NEVER exported and only the serialized
    owner-signed tx (with ``L1Sig``) crosses out.

    Split custody: the signer alone cannot supply the owner's L1 signature, and this
    wallet alone cannot build the L2-signed payload. With no ``payload_backend`` a
    fail-closed default REFUSES rather than building locally from a throwaway key.

    Fail-closed: ``is_available()`` is true only when a REAL, available Privy client is
    present AND a wallet id + owner address are configured. The ``(account_index,
    api_key_index, nonce)`` are bound at construction because the shared port method
    ``register_api_key`` carries only the public key.
    """

    def __init__(
        self,
        *,
        privy_client: PrivyClientPort,
        wallet_id: str,
        owner_address: str,
        account_index: int,
        api_key_index: int,
        nonce: int = 0,
        payload_backend: Optional[ChangePubKeyPayloadSource] = None,
    ) -> None:
        self._privy = privy_client
        self._wallet_id = wallet_id or ""
        self._owner_address = owner_address or ""
        self._account_index = int(account_index)
        self._api_key_index = int(api_key_index)
        self._nonce = int(nonce)
        # Fail-closed default: refuse to build the payload locally (no throwaway key).
        self._payload_backend: ChangePubKeyPayloadSource = (
            payload_backend or _RefusingChangePubKeyPayloadSource()
        )

    def is_available(self) -> bool:
        if not self._wallet_id or not self._owner_address:
            return False
        try:
            return bool(self._privy is not None and self._privy.is_available())
        except Exception:  # noqa: BLE001 - a broken client is treated as unavailable
            return False

    def owner_address(self, *, agent_id: int, environment: str) -> str:
        if not self._owner_address:
            raise SignerBoundaryError("owner address not configured (fail closed)")
        return self._owner_address

    def _sign_serialized_change_pub_key(
        self, *, environment: str, public_key: str
    ) -> str:
        if not self.is_available():
            raise SignerBoundaryError(
                "Privy owner-wallet signing unavailable (fail closed)"
            )

        def sign_digest(digest: bytes) -> bytes:
            signature = self._privy.sign_hash(
                wallet_id=self._wallet_id,
                hash_hex="0x" + digest.hex(),
                environment=environment,
            )
            return _privy_sig_to_bytes(signature)

        # The payload is built INSIDE the isolated signer, bound to the real custodied
        # key being registered — never locally from a throwaway key. This adapter only
        # adds the owner's L1 signature over the signer-built message.
        serialized = external_sign_change_pub_key(
            payload_source=self._payload_backend.fetch_payload,
            sign_digest=sign_digest,
        )
        # Self-audit: the serialized owner-signed tx must carry no private material.
        _assert_no_private_material(
            {"serialized_change_pub_key_tx": serialized},
            label="serialized-change-pub-key-tx",
        )
        return serialized

    def register_api_key(
        self, *, agent_id: int, environment: str, public_key: str
    ) -> str:
        return self._sign_serialized_change_pub_key(
            environment=environment, public_key=public_key
        )

    def rotate_api_key(
        self, *, agent_id: int, environment: str, new_public_key: str
    ) -> str:
        return self._sign_serialized_change_pub_key(
            environment=environment, public_key=new_public_key
        )

    def revoke_api_key(
        self, *, agent_id: int, environment: str, api_key_index: int
    ) -> str:
        # Revocation is not a ChangePubKey message and submission remains disabled;
        # this backend does not owner-sign revocations. Fail closed.
        raise SignerBoundaryError(
            "revoke is not owner-signable via the ChangePubKey backend (fail closed)"
        )


# --------------------------------------------------------------------------- #
# 3) Keygen adapter over the isolated signer
# --------------------------------------------------------------------------- #
@runtime_checkable
class KeygenBackend(Protocol):
    """The isolated signer's keygen: returns ``(public_key, fingerprint)`` only."""

    def generate_keypair(self) -> tuple[str, str]: ...


class SignerKeygenAdapter(ApiKeyGenPort):
    """Real :class:`ApiKeyGenPort` calling the isolated signer's keygen.

    Returns ONLY ``(public_key, fingerprint)``. The API private key is generated and
    retained inside the signer and is asserted never to cross this boundary — a keygen
    that returns anything beyond the 2-tuple is refused fail-closed.
    """

    def __init__(self, *, backend: KeygenBackend) -> None:
        self._backend = backend

    def generate_keypair(self) -> tuple[str, str]:
        result = self._backend.generate_keypair()
        if not (isinstance(result, tuple) and len(result) == 2):
            raise SignerBoundaryError(
                "keygen must return exactly (public_key, fingerprint); refusing extra "
                "material (a third element could leak the API private key)"
            )
        public_key, fingerprint = result
        if not (isinstance(public_key, str) and isinstance(fingerprint, str)):
            raise SignerBoundaryError(
                "keygen must return (public_key, fingerprint) as strings"
            )
        # Self-audit: neither returned value may look like private key material.
        _assert_no_private_material(
            {"public_key": public_key, "public_key_fingerprint": fingerprint},
            label="keygen-result",
        )
        return public_key, fingerprint


# --------------------------------------------------------------------------- #
# 4) Registration submit adapter
# --------------------------------------------------------------------------- #
@runtime_checkable
class RegistrationSubmissionBackend(Protocol):
    """Submits an owner-signed api-key lifecycle tx to the venue; returns an id."""

    def is_available(self) -> bool: ...

    def submit(self, *, operation: str, signed_tx: dict) -> str: ...


class SignerSubmitAdapter(RegistrationSubmitPort):
    """Real :class:`RegistrationSubmitPort` submitting the owner-signed change/revoke.

    Only the ``change_pub_key`` / ``revoke_api_key`` operations may be submitted; the
    submitted payload is self-audited (no private-key-shaped field) and the return value
    is a plain submission id — the API private key is never returned.
    """

    def __init__(self, *, backend: RegistrationSubmissionBackend) -> None:
        self._backend = backend

    def is_available(self) -> bool:
        try:
            return bool(self._backend.is_available())
        except Exception:  # noqa: BLE001
            return False

    def submit(
        self, *, agent_id: int, environment: str, operation: str, signed_tx: dict
    ) -> str:
        if operation not in _REGISTRATION_OPERATIONS:
            raise SignerBoundaryError(
                f"operation {operation!r} is not a submittable registration op "
                "(change_pub_key / revoke_api_key only)"
            )
        if not self.is_available():
            raise SignerBoundaryError(
                "registration submission disabled (fail closed)"
            )
        _assert_no_private_material(signed_tx, label="submit-signed-tx")
        submission_id = self._backend.submit(operation=operation, signed_tx=signed_tx)
        if not isinstance(submission_id, str) or not submission_id:
            raise SignerBoundaryError("submission backend must return a submission id")
        _assert_no_private_material(
            {"submission_id": submission_id}, label="submission-id"
        )
        return submission_id


__all__ = [
    "HttpRegistrationReadAdapter",
    "PrivyOwnerSigningAdapter",
    "PrivyChangePubKeyOwnerWallet",
    "ChangePubKeyPayloadSource",
    "SignerKeygenAdapter",
    "SignerSubmitAdapter",
    "KeygenBackend",
    "RegistrationSubmissionBackend",
    "mask_address",
]
