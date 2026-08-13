"""purp-lighter-signer — isolated Lighter order signer (Plan 6).

Security posture (fail-closed):
- PRIVATE networking only; no public domain (see railway.toml).
- Holds the Lighter API private key ONLY via this service's own secret env
  (LIGHTER_API_PRIVATE_KEY); it is never present in purp-api / purp-worker / frontends,
  and it is NEVER returned in a response, logged, or embedded in an error message.
- Accepts ONLY the typed Purp order operation union. No generic sign-bytes, no generic
  SDK invocation, no withdrawal / transfer / api-key / account / subaccount / staking.
- Bound to EXACTLY ONE environment via ``PURP_LIGHTER_ENVIRONMENT`` (default
  ``testnet``; only ``testnet`` / ``mainnet`` are valid). A ``mainnet`` binding is
  inert until additionally armed with ``PURP_LIGHTER_MAINNET_ENABLED=true``; while
  unarmed (or if the binding is invalid) the signer REFUSES every order request and
  never falls back to a different venue's endpoints.
- Reports readiness=false with reason LIGHTER_ROBINHOOD_VENUE_FACTS_UNVERIFIED and keeps
  submission disabled (PURP_LIGHTER_SUBMISSION_ENABLED must be explicitly true AND facts
  verified) until the Robinhood-Lighter deployment facts are confirmed.
- Requires an internal shared-secret token on every request.

When — AND ONLY WHEN — the environment binding is armed, venue facts are verified,
submission is explicitly enabled, and an API private key is present in THIS service's
own secret env, ``/v1/order`` invokes the OFFICIAL ``lighter.signer_client.SignerClient``
(pinned to the bound endpoint profile — ``ROBINHOOD_TESTNET`` / signing-domain
``chain_id=300`` or ``ROBINHOOD_MAINNET`` / ``chain_id=466324``), calls the official
``sign_create_order`` / ``sign_cancel_order`` and submits the signed transaction via the
SDK. The DEFAULT is fully fail-closed (503): the SDK is never imported nor a key
materialized on any fail-closed path.
"""
from __future__ import annotations

import ctypes
import functools
import hashlib
import hmac
import importlib.util
import json
import logging
import os
import platform
import sys
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any

from fastapi import FastAPI, Header, HTTPException
from pydantic import BaseModel

try:
    from app import custody  # normal: the signer's OWN `app` package
except Exception:  # loaded by file path (e.g. api integration tests) — `app` is another package
    import importlib.util as _ilu

    _custody_spec = _ilu.spec_from_file_location(
        "purp_lighter_signer_custody", Path(__file__).resolve().parent / "custody.py"
    )
    custody = _ilu.module_from_spec(_custody_spec)  # type: ignore[assignment]
    # Register BEFORE exec so dataclass(slots=True) can resolve its own module.
    sys.modules[_custody_spec.name] = custody
    _custody_spec.loader.exec_module(custody)  # type: ignore[union-attr]

# Reuse the shared boundary allowlist so the service and app agree on the op set.
try:
    from app.signer.lighter_boundary import (  # type: ignore
        VENUE_FACTS_UNVERIFIED,
        assert_allowed_operation,
        SignerBoundaryError,
    )
except Exception:  # standalone container without the api package on path
    VENUE_FACTS_UNVERIFIED = "LIGHTER_ROBINHOOD_VENUE_FACTS_UNVERIFIED"

    _ALLOWED = {"create_order", "modify_order", "cancel_order", "cancel_all_orders"}
    _DENIED = {
        "withdraw", "transfer", "change_api_key", "create_api_key", "create_sub_account",
        "update_leverage", "update_margin", "stake_assets", "unstake_assets",
        "sign_bytes", "generic_sdk_call", "arbitrary_transaction",
    }

    class SignerBoundaryError(Exception):
        ...

    def assert_allowed_operation(op: str) -> str:
        if op in _DENIED or op not in _ALLOWED:
            raise SignerBoundaryError(f"operation {op!r} not allowed")
        return op


SERVICE_ID = os.environ.get("PURP_SIGNER_SERVICE_ID", "purp-lighter-signer")

app = FastAPI(title="purp-lighter-signer", docs_url=None, redoc_url=None, openapi_url=None)


# --------------------------------------------------------------------------- #
# Configuration — read live from THIS service's own env each request so an
# operator can arm the signer (and tests can drive it) without a restart, and so
# the private key is only ever materialized transiently inside a request.
# --------------------------------------------------------------------------- #
def _env_bool(name: str) -> bool:
    return os.environ.get(name, "false").strip().lower() == "true"


def _env_int(name: str) -> int | None:
    raw = os.environ.get(name)
    if raw is None or raw.strip() == "":
        return None
    try:
        return int(raw)
    except (TypeError, ValueError):
        return None


def _internal_token() -> str:
    return os.environ.get("PURP_SIGNER_INTERNAL_TOKEN", "")


def _submission_enabled() -> bool:
    return _env_bool("PURP_LIGHTER_SUBMISSION_ENABLED")


# --------------------------------------------------------------------------- #
# Environment binding — this signer instance is bound to EXACTLY ONE Lighter
# environment, read live from its own env. ``mainnet`` additionally requires an
# explicit arming flag; until armed (or if the binding is invalid) the signer
# refuses every order request and never falls back to a different venue.
# --------------------------------------------------------------------------- #
_VALID_ENVIRONMENTS: tuple[str, ...] = ("testnet", "mainnet")

# Sanitized readiness/refusal reason for a binding that is not usable (mainnet
# configured but not armed, or an invalid PURP_LIGHTER_ENVIRONMENT value). It is a
# constant label only — never a secret, an env value, or a venue URL.
ENVIRONMENT_BINDING_UNARMED = "LIGHTER_ENVIRONMENT_BINDING_UNARMED"


def _configured_environment() -> str:
    """The environment this signer instance is bound to (default ``testnet``).

    Only ``testnet`` / ``mainnet`` are valid; anything else fails closed to an
    ``unbound`` sentinel that matches no request and resolves no live profile.
    """
    raw = os.environ.get("PURP_LIGHTER_ENVIRONMENT", "testnet").strip().lower()
    return raw if raw in _VALID_ENVIRONMENTS else "unbound"


def _mainnet_armed() -> bool:
    """Explicit mainnet arming flag (same truthy parsing as _submission_enabled)."""
    return _env_bool("PURP_LIGHTER_MAINNET_ENABLED")


def _environment_bound_and_armed() -> bool:
    """True only when the binding is usable: ``testnet``, or ``mainnet`` AND armed.

    An invalid binding, or ``mainnet`` without the arming flag, is NOT usable — the
    signer must refuse every order request rather than fall back to a live venue.
    """
    env = _configured_environment()
    if env == "testnet":
        return True
    if env == "mainnet":
        return _mainnet_armed()
    return False


def _venue_facts_verified() -> bool:
    return _env_bool("PURP_LIGHTER_VENUE_FACTS_VERIFIED")


def _api_private_key() -> str:
    """The Lighter API private key from THIS service's own secret env.

    NEVER returned in a response, logged, or embedded in an exception message.
    """
    return os.environ.get("LIGHTER_API_PRIVATE_KEY", "").strip()


def _custody_signing_key_present(account_index: int, api_key_index: int) -> bool:
    """True when a durable custody record for this slot is present AND readable.

    Best-effort + fail-safe (never raises, never decrypts): durable custody
    disabled, an unconfigured/missing volume, a wrong KEK, or a corrupt/absent
    record all yield ``False`` so the caller fails closed. Reads ONLY public
    material (``load_public``) — the private key is never materialized here.
    """
    if not custody.durable_custody_enabled():
        return False
    try:
        store = custody.build_key_store()
        slot = custody.Slot(account_index=account_index, api_key_index=api_key_index)
        return store.load_public(slot) is not None
    except custody.CustodyError:
        return False


def _signing_key_available(account_index: int, api_key_index: int) -> bool:
    """Whether a signing key can be resolved for a slot WITHOUT materializing it.

    Precedence mirrors :func:`_resolve_signing_key`: the env key wins, else a
    durable custody record for the slot. Used by the fail-closed gate + readiness;
    the secret itself is only ever read transiently inside :func:`_submit_via_sdk`.
    """
    if _api_private_key():
        return True
    return _custody_signing_key_present(account_index, api_key_index)


def _resolve_signing_key(resolved: "_ResolvedOrder") -> str:
    """Resolve the Lighter API private key for a CLEARED order, fail-closed.

    Precedence:
      1. env ``LIGHTER_API_PRIVATE_KEY`` when non-empty (existing behaviour);
      2. else, when durable custody is enabled, the envelope-decrypted key for the
         RESOLVED slot (``account_index`` / ``api_key_index`` — already fenced);
      3. else fail closed (503 "no api key configured").

    Any custody failure (missing volume, wrong KEK, corruption, missing/mismatched
    slot) fails closed with a sanitized 503 — NEVER a plaintext-key path or any key
    material. The returned key is transient: the caller passes it straight to the
    SDK constructor and drops it. NEVER logged, returned, or embedded in an error.
    """
    env_key = _api_private_key()
    if env_key:
        return env_key
    if custody.durable_custody_enabled():
        try:
            store = custody.build_key_store()
            slot = custody.Slot(
                account_index=resolved.account_index,
                api_key_index=resolved.api_key_index,
            )
            secret = store.load_secret(slot)
        except custody.CustodyError as exc:
            # Sanitized reason only; the CustodyError message is itself sanitized
            # and is never serialized into the HTTP response body by FastAPI.
            raise HTTPException(
                status_code=503, detail="signing key unavailable"
            ) from exc
        if secret:
            return secret
    raise HTTPException(status_code=503, detail="no api key configured")


@dataclass(frozen=True, slots=True)
class _Fence:
    """The venue-account coordinates this signer instance is bound to.

    ``None`` means the coordinate is not fenced by config (any value accepted).
    When set, an inbound request whose corresponding index differs is REJECTED
    (403) before the SDK is ever constructed — a stale/misrouted request can never
    sign for a different account, api-key, or market.
    """

    account_index: int | None
    api_key_index: int | None
    market_index: int | None


def _api_key_configured(fence: "_Fence") -> bool:
    """Readiness boolean: is a signing key present? (env key, or a durable custody
    key for the CONFIGURED slot). Never exposes any key material — a boolean only.

    When the fence does not pin both account + api-key indices we cannot name a
    single custody slot, so we keep the prior behaviour (the env-key boolean).
    """
    if _api_private_key():
        return True
    if fence.account_index is None or fence.api_key_index is None:
        return False
    return _custody_signing_key_present(fence.account_index, fence.api_key_index)


def _fence() -> _Fence:
    return _Fence(
        account_index=_env_int("PURP_LIGHTER_FENCED_ACCOUNT_INDEX"),
        api_key_index=_env_int("PURP_LIGHTER_FENCED_API_KEY_INDEX"),
        market_index=_env_int("PURP_LIGHTER_FENCED_MARKET_INDEX"),
    )


def _scale_decimals(name: str) -> int:
    """Fixed-point scale exponent from this service's own config (default 0).

    Production wires the authoritative market precision here; it lets the signer
    turn the decimal-string quantity/price into the integer base units the SDK
    requires without trusting any precision claimed by the caller.
    """
    value = _env_int(name)
    return value if value is not None and value >= 0 else 0


def _auth(token: str | None) -> None:
    expected = _internal_token()
    if not expected or not token or not hmac.compare_digest(token, expected):
        raise HTTPException(status_code=401, detail="unauthorized")


class OrderRequest(BaseModel):
    operation: str
    environment: str
    agent_id: int
    lighter_account_index: int
    api_key_index: int
    market_id: int
    payload: dict[str, Any] = {}
    request_id: str
    idempotency_key: str
    fencing_token: int
    expires_at_ms: int


@app.get("/health")
def health() -> dict[str, Any]:
    return {"status": "ok", "service": SERVICE_ID}


# --------------------------------------------------------------------------- #
# Build provenance + native-signer attestation (readiness self-verification).
#
# All of this is SANITIZED metadata (booleans + content hashes only). It never
# reads, materializes, or exposes the private key, the internal token, wallet
# material, or any signature — the readiness probe stays unauthenticated by
# design, so nothing secret may ever appear here.
# --------------------------------------------------------------------------- #

# The exact build_info.json value fields the readiness probe passes through.
# migration_head and the private _note are deliberately excluded — the probe
# reports only these deployment-provenance facts.
_BUILD_INFO_KEYS: tuple[str, ...] = (
    "schema",
    "service_root",
    "source_git_sha",
    "build_timestamp_utc",
    "tree_sha256",
    "no_paper_active_violations",
    "no_paper_files_scanned",
    "scanner_sha256",
)


def _service_root() -> Path:
    """The directory that owns this service (contains ``app/`` and build_info.json).

    ``__file__`` == ``<root>/app/main.py`` in BOTH the container image layout
    (``/app/app/main.py`` -> ``/app``) and the repo checkout
    (``services/purp-lighter-signer/app/main.py`` -> ``services/purp-lighter-signer``),
    so ``parents[1]`` resolves the service root uniformly.
    """
    return Path(__file__).resolve().parents[1]


def _build_info_path() -> Path:
    """Resolve build_info.json robustly (env override wins, for tests/ops)."""
    override = os.environ.get("PURP_BUILD_INFO_PATH")
    if override:
        return Path(override)
    return _service_root() / "build_info.json"


@functools.lru_cache(maxsize=8)
def _load_build_info(path_str: str) -> dict[str, Any] | None:
    """Load build_info.json ONCE per path and pass through only the value fields.

    A missing or corrupt file yields ``None`` (fail-closed: ``build_tree_match``
    is then False and the probe advertises an unverified artifact).
    """
    try:
        with open(path_str, "r", encoding="utf-8") as fh:
            raw = json.load(fh)
    except Exception:
        return None
    if not isinstance(raw, dict):
        return None
    return {key: raw.get(key) for key in _BUILD_INFO_KEYS}


def _tree_sha256(root: Path) -> tuple[str, int]:
    """Canonical content hash of this service's ``app/`` Python tree.

    MUST match the attestation generator byte-for-byte:
      * every ``app/**/*.py`` file under ``root``, sorted by POSIX relpath;
      * per-file line ``f"{sha256(bytes.replace(b'\\r', b'')).hexdigest()}  {relpath}\\n"``
        (CR-stripped so the hash is line-ending agnostic across OSes);
      * tree hash == sha256 of the UTF-8 concatenation of all lines.

    Returns ``(hex_digest, file_count)``.
    """
    app_dir = root / "app"
    files = sorted(
        (p for p in app_dir.rglob("*.py") if p.is_file()),
        key=lambda p: p.relative_to(root).as_posix(),
    )
    lines: list[str] = []
    for path in files:
        rel = path.relative_to(root).as_posix()
        data = path.read_bytes().replace(b"\r", b"")
        lines.append(f"{hashlib.sha256(data).hexdigest()}  {rel}\n")
    tree = hashlib.sha256("".join(lines).encode("utf-8")).hexdigest()
    return tree, len(files)


@functools.lru_cache(maxsize=1)
def _computed_tree_sha256() -> tuple[str, int]:
    """Hash the DEPLOYED app tree once (the artifact does not change at runtime)."""
    return _tree_sha256(_service_root())


def _native_signer_filename() -> str | None:
    """The native Lighter signer artifact expected for THIS platform, or None."""
    machine = platform.machine().lower()
    if sys.platform.startswith("linux"):
        if machine in ("x86_64", "amd64"):
            return "lighter-signer-linux-amd64.so"
        if machine in ("aarch64", "arm64"):
            return "lighter-signer-linux-arm64.so"
    elif sys.platform == "win32":
        return "lighter-signer-windows-amd64.dll"
    elif sys.platform == "darwin":
        if machine in ("arm64", "aarch64"):
            return "lighter-signer-darwin-arm64.dylib"
        return "lighter-signer-darwin-amd64.dylib"
    return None


@functools.lru_cache(maxsize=1)
def _native_signer() -> tuple[bool, str | None]:
    """Locate + hash the native signer WITHOUT executing the ``lighter`` package.

    Uses ``find_spec`` (no import side effects) to find the package location and
    hashes the platform-matched ``signers/*`` artifact. Returns ``(loaded, sha256)``;
    any failure -> ``(False, None)`` (fail-closed).
    """
    try:
        filename = _native_signer_filename()
        if not filename:
            return (False, None)
        spec = importlib.util.find_spec("lighter")
        if spec is None or not spec.submodule_search_locations:
            return (False, None)
        for location in spec.submodule_search_locations:
            artifact = Path(location) / "signers" / filename
            if artifact.is_file():
                return (True, hashlib.sha256(artifact.read_bytes()).hexdigest())
        return (False, None)
    except Exception:
        return (False, None)


def _sdk_distribution() -> tuple[str | None, str | None]:
    """Installed lighter-sdk distribution + version via metadata ONLY.

    Never imports the ``lighter`` package modules. Returns ``(None, None)`` when
    the distribution is not installed.
    """
    try:
        from importlib.metadata import version

        return ("lighter-sdk", version("lighter-sdk"))
    except Exception:
        return (None, None)


@functools.lru_cache(maxsize=4)
def _endpoint_binding(environment: str) -> tuple[str | None, int | None, str | None]:
    """SINGLE source of truth for the endpoint profile bound to ``environment``.

    Returns ``(profile_name, signing_domain_chain_id, api_url)`` — the SAME constants
    used by BOTH the readiness probe and ``_submit_via_sdk`` (no duplicated chain-id
    literals). ``testnet`` -> ``("robinhood_testnet", 300)``; ``mainnet`` ->
    ``("robinhood_mainnet", 466324)``. Any invalid environment, or any
    import/attribute failure, fails closed to ``(None, None, None)``.

    Cached by the ``environment`` argument (not by live env-var reads), so a test
    that varies ``PURP_LIGHTER_ENVIRONMENT`` selects a distinct cache entry; call
    ``_endpoint_binding.cache_clear()`` when stubbing the SDK profile module.
    """
    try:
        if environment == "testnet":
            from lighter.endpoint_profiles import ROBINHOOD_TESTNET as profile

            name, chain_id = "robinhood_testnet", 300
        elif environment == "mainnet":
            # The official SDK (verified against lighter-sdk 1.1.x) exports the
            # Robinhood MAINNET profile as ``ROBINHOOD`` (name="robinhood",
            # chain_id=466324). Prefer an explicit ``ROBINHOOD_MAINNET`` if a
            # future SDK adds one; fall back to ``ROBINHOOD``. The pinned
            # signing-domain chain id below is verified against the profile
            # either way, so a wrong/renamed profile still fails closed.
            try:
                from lighter.endpoint_profiles import ROBINHOOD_MAINNET as profile
            except ImportError:
                from lighter.endpoint_profiles import ROBINHOOD as profile

            name, chain_id = "robinhood_mainnet", 466324
        else:
            return (None, None, None)
        api_url = getattr(profile, "api_url", None)
        if not api_url:
            return (None, None, None)
        # Defense in depth: the SDK profile's own signing-domain chain id must
        # equal the verified constant for this binding; a mismatched/renamed
        # profile fails closed rather than signing on an unexpected domain.
        profile_chain_id = getattr(profile, "chain_id", None)
        if profile_chain_id is not None and int(profile_chain_id) != chain_id:
            return (None, None, None)
        return (name, chain_id, api_url)
    except Exception:
        return (None, None, None)


def _environment_profile() -> tuple[str | None, int | None]:
    """The bound endpoint profile + signing-domain chain id, or ``(None, None)``.

    Reflects ``PURP_LIGHTER_ENVIRONMENT`` truthfully (``robinhood_testnet`` / ``300``
    or ``robinhood_mainnet`` / ``466324``) when the matching official profile imports
    and carries a truthy ``api_url`` — the SAME signing constants ``_submit_via_sdk``
    passes to the SDK. Any invalid binding or import/attribute failure -> nulls.
    """
    name, chain_id, _api_url = _endpoint_binding(_configured_environment())
    return (name, chain_id)


@app.get("/readiness")
def readiness() -> dict[str, Any]:
    """Canonical v2 readiness contract (UNAUTHENTICATED; sanitized fields only).

    Every field is a boolean, a content hash, a pinned constant, or passthrough
    build provenance — NEVER the private key (or any part/length/prefix of it),
    the internal token, a signature, or wallet material.
    """
    submission_enabled = _submission_enabled()
    venue_facts_verified = _venue_facts_verified()
    # The environment binding must be usable (testnet, or armed mainnet) before the
    # signer can ever be ready — an unarmed mainnet / invalid binding is NOT ready.
    environment_armed = _environment_bound_and_armed()
    ready = venue_facts_verified and submission_enabled and environment_armed
    if ready:
        reason = None
    elif not environment_armed:
        # Sanitized label only — never the env value or a venue URL.
        reason = ENVIRONMENT_BINDING_UNARMED
    else:
        reason = VENUE_FACTS_UNVERIFIED

    fence = _fence()
    sdk_distribution, sdk_version = _sdk_distribution()
    native_loaded, native_sha = _native_signer()
    environment_profile, signing_domain_chain_id = _environment_profile()

    build = _load_build_info(str(_build_info_path()))
    computed_tree, _tree_files = _computed_tree_sha256()
    # Self-verification: the deployed artifact matches its own attestation ONLY
    # when a build record is present AND its tree hash equals what we recompute.
    # With the fail-closed placeholder (tree_sha256=null) this is False by design.
    build_tree_match = bool(build) and build.get("tree_sha256") == computed_tree

    # Durable custody status — SANITIZED only (booleans, a backend label, a pinned
    # version, and a NON-secret 12-hex KEK fingerprint). custody_status() never
    # raises and NEVER exposes the KEK, ciphertext, or any key material.
    custody_state = custody.custody_status()
    custody_view = {
        "storage_backend": custody_state.storage_backend,
        "format_version": custody_state.format_version,
        "volume_present": custody_state.volume_present,
        "kek_present": custody_state.kek_present,
        "kek_id": custody_state.kek_id,
        "encrypted_key_present": custody_state.encrypted_key_present,
        # Public fingerprints only (sha256(public)[:16]); empty when no key exists.
        "key_fingerprints": list(custody_state.key_fingerprints),
        "durable_enabled": custody.durable_custody_enabled(),
    }

    return {
        "schema_version": 2,
        "service": SERVICE_ID,
        "ready": ready,
        "reason": reason,
        "submission_enabled": submission_enabled,
        "venue_facts_verified": venue_facts_verified,
        # Booleans only — the key/token themselves are NEVER exposed. Reflects the
        # env key OR a durable custody key for the CONFIGURED slot; when the fence
        # leaves the slot unset we cannot name a custody slot, so this keeps the
        # prior env-key behaviour rather than guessing.
        "api_key_configured": _api_key_configured(fence),
        "account_index_configured": fence.account_index is not None,
        "api_key_index_configured": fence.api_key_index is not None,
        "sdk_distribution": sdk_distribution,
        "sdk_version": sdk_version,
        "native_signer_loaded": native_loaded,
        "native_signer_sha256": native_sha,
        "environment_profile": environment_profile,
        "signing_domain_chain_id": signing_domain_chain_id,
        "build": build,
        "build_tree_match": build_tree_match,
        # Durable custody posture (sanitized; no secrets, KEK, or key material).
        "custody": custody_view,
        # NOTE: unresolved-UNKNOWN reconciliation counts are intentionally NOT
        # reported here — they live in the API's database, not this stateless
        # signer, so surfacing them would be neither authoritative nor its role.
    }


# Idempotency/replay guard. Durable on the signer-only volume when custody is
# enabled (survives a restart / a second replica); otherwise the in-memory set
# below (a testnet signer without a volume still gets per-process protection).
_SEEN_KEYS: set[str] = set()

# Cached durable guard, rebuilt when the custody dir env changes (tests point it
# at fresh tmp volumes). ``None`` means no durable volume -> in-memory fallback.
_REPLAY_GUARD: "custody.DurableReplayGuard | None" = None
_REPLAY_GUARD_DIR: str | None = None


def _durable_replay_guard() -> "custody.DurableReplayGuard | None":
    """The durable replay guard on the custody volume, or ``None`` when durable
    custody is not enabled / the volume is absent (caller falls back to memory).

    Rebuilt if ``PURP_SIGNER_CUSTODY_DIR`` changes. Any construction failure
    degrades to ``None`` (in-memory) rather than dropping replay protection.
    """
    global _REPLAY_GUARD, _REPLAY_GUARD_DIR
    if not custody.durable_custody_enabled():
        return None
    base = os.environ.get(custody.ENV_CUSTODY_DIR, "").strip()
    if not base or not Path(base).is_dir():
        return None
    if _REPLAY_GUARD is None or _REPLAY_GUARD_DIR != base:
        try:
            _REPLAY_GUARD = custody.build_replay_guard()
            _REPLAY_GUARD_DIR = base
        except custody.CustodyError:
            _REPLAY_GUARD = None
            _REPLAY_GUARD_DIR = None
            return None
    return _REPLAY_GUARD


def _reserve_idempotency_key(key: str) -> bool:
    """Reserve an idempotency key exactly once.

    Returns ``True`` on the FIRST reservation (proceed) and ``False`` on a replay
    (caller -> 409). Uses the durable volume-backed guard when available; otherwise
    the in-memory set. A durable-store hiccup degrades to the in-memory guard rather
    than dropping replay protection for this process.
    """
    guard = _durable_replay_guard()
    if guard is not None:
        try:
            return guard.check_and_reserve(key)
        except Exception:
            # Fall through to the in-memory guard on any unexpected durable error.
            pass
    if key in _SEEN_KEYS:
        return False
    _SEEN_KEYS.add(key)
    return True


@dataclass(frozen=True, slots=True)
class _ResolvedOrder:
    """A request that passed EVERY fail-closed gate and is cleared to invoke the
    official SDK. Holds only public order coordinates + the fenced indices; the
    private key is fetched transiently inside the adapter and never stored here."""

    operation: str
    account_index: int
    api_key_index: int
    market_index: int
    payload: dict[str, Any]


def sign_order_logic(req: "OrderRequest", now_ms: int) -> _ResolvedOrder:
    """Pure request-validation + fail-closed decision.

    Gate ordering is load-bearing (every gate runs BEFORE the SDK is touched):

      1. operation allowlist   -> 403 (deny withdraw/transfer/generic-sign/etc.)
      2. environment binding    -> 503 (binding unusable: unarmed mainnet / invalid)
                                    then 403 (request env must equal the signer's
                                    bound env; a request for any other venue never
                                    reaches submit)
      3. request expiry          -> 400 (short-lived requests only)
      4. fencing token present   -> 400
      5. index fencing           -> 403 (account/api-key/market must match the
                                    signer's OWN configured fence; a mismatch is
                                    rejected before any key is read)
      6. idempotency / replay    -> 409 (marked here; a retry never double-submits)
      7. armed gate              -> 503 (facts verified AND submission enabled)
      8. api key present         -> 503 (key provisioned into THIS service's secret)

    Returns a :class:`_ResolvedOrder` only when ALL gates pass; otherwise raises.
    """
    # (1) operation allowlist (reject withdrawal/transfer/generic/etc.)
    try:
        assert_allowed_operation(req.operation)
    except SignerBoundaryError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    # (2) environment binding: this signer instance is bound to EXACTLY ONE
    # environment. If that binding is not usable (mainnet configured but not armed,
    # or an invalid PURP_LIGHTER_ENVIRONMENT), refuse EVERY request (503) — never a
    # silent fallback to another venue's endpoints. Otherwise the request's declared
    # environment must exactly equal the signer's bound environment, else 403.
    bound_environment = _configured_environment()
    if not _environment_bound_and_armed():
        raise HTTPException(status_code=503, detail=ENVIRONMENT_BINDING_UNARMED)
    if req.environment != bound_environment:
        raise HTTPException(
            status_code=403, detail=f"environment must be {bound_environment}"
        )
    # (3) short request expiry
    if req.expires_at_ms <= 0 or now_ms > req.expires_at_ms:
        raise HTTPException(status_code=400, detail="request expired or missing expiry")
    # (4) fencing token required
    if req.fencing_token <= 0:
        raise HTTPException(status_code=400, detail="fencing_token required")
    # (5) index fencing: a request must target THIS signer's bound coordinates.
    fence = _fence()
    if fence.account_index is not None and req.lighter_account_index != fence.account_index:
        raise HTTPException(status_code=403, detail="account_index outside signer fence")
    if fence.api_key_index is not None and req.api_key_index != fence.api_key_index:
        raise HTTPException(status_code=403, detail="api_key_index outside signer fence")
    if fence.market_index is not None and req.market_id != fence.market_index:
        raise HTTPException(status_code=403, detail="market_index outside signer fence")
    # (6) idempotency / replay — durable on the signer volume when custody is
    # enabled (survives a restart / a second replica), else in-memory. Reserved
    # HERE, before the arming/key gates, so a retry never double-submits.
    if not _reserve_idempotency_key(req.idempotency_key):
        raise HTTPException(status_code=409, detail="replayed idempotency_key")
    # (7) fail closed until venue facts verified + submission explicitly enabled.
    if not (_venue_facts_verified() and _submission_enabled()):
        raise HTTPException(status_code=503, detail=VENUE_FACTS_UNVERIFIED)
    # (8) fail closed until a signing key is available for THIS slot — the env key,
    # or a durable custody record. The secret itself is materialized transiently in
    # _submit_via_sdk; here we only assert availability (never read the private key).
    if not _signing_key_available(req.lighter_account_index, req.api_key_index):
        raise HTTPException(status_code=503, detail="no api key configured")
    # Cleared: hand the public coordinates to the SDK adapter.
    return _ResolvedOrder(
        operation=req.operation,
        account_index=req.lighter_account_index,
        api_key_index=req.api_key_index,
        market_index=req.market_id,
        payload=dict(req.payload),
    )


# --------------------------------------------------------------------------- #
# Official-SDK adapter — invoked ONLY for a fully-cleared _ResolvedOrder.
# --------------------------------------------------------------------------- #
def _to_int_scaled(raw: Any, decimals: int) -> int:
    """Turn a decimal string/number into integer base units at ``decimals``."""
    try:
        return int((Decimal(str(raw)) * (Decimal(10) ** decimals)).to_integral_value())
    except (InvalidOperation, TypeError, ValueError) as exc:
        raise HTTPException(status_code=400, detail="unparseable numeric field") from exc


#: The venue's hard ceiling for ClientOrderIndex (2**48 - 1). Signing fails with
#: "ClientOrderIndex should not be larger than 281474976710655" above it.
MAX_CLIENT_ORDER_INDEX = 281474976710655


def _client_order_index(payload: dict[str, Any]) -> int:
    """Deterministic client-order index within the venue's 48-bit ceiling.

    Prefers an explicit integer supplied by the caller; otherwise derives a stable
    value from the client order id so a retry maps to the SAME index (idempotent).

    The derivation previously took SEVEN bytes of the digest (up to 2**56-1),
    which overflows the venue's 2**48-1 limit roughly 99.6% of the time -- every
    dispatched order failed to sign. Six bytes fit the ceiling exactly while
    keeping the value deterministic; an explicit caller value is clamped rather
    than silently rejected downstream.
    """
    explicit = payload.get("client_order_index")
    if isinstance(explicit, int) and not isinstance(explicit, bool):
        return max(0, min(int(explicit), MAX_CLIENT_ORDER_INDEX))
    ref = str(payload.get("client_order_id") or payload.get("correlation_id") or "")
    digest = hashlib.sha256(ref.encode("utf-8")).digest()[:6]
    return int.from_bytes(digest, "big") & MAX_CLIENT_ORDER_INDEX


#: Every order this signer emits is a marketable limit with IMMEDIATE_OR_CANCEL
#: time-in-force, and the venue requires IOC orders to carry expiry 0 -- the
#: SDK's own ``DEFAULT_IOC_EXPIRY``, which it passes for every IOC order it
#: builds. An epoch-millisecond expiry is rejected outright by the native
#: signer with "OrderExpiry is invalid", so no order could ever be signed.
_IOC_ORDER_EXPIRY = 0


#: SDK sentinel meaning "resolve the account's current nonce from the venue".
_AUTO_NONCE = -1


def _venue_nonce(payload: dict[str, Any]) -> int:
    """The nonce to sign with, defaulting to venue auto-resolution.

    A caller-supplied ``0`` is indistinguishable from an unset field, and
    sending a stale nonce gets the transaction rejected -- which is exactly what
    happened in production: the venue was at nonce 3 while every dispatch
    carried 0, so submission failed with a 502 and the order state went UNKNOWN.

    Only a POSITIVE explicit nonce is honoured. Anything else auto-resolves,
    which is both safe and correct: the signer is the venue-facing component and
    the only one that can know the current value, and auto-resolution yields 0
    naturally for a brand-new account.
    """
    nonce = payload.get("nonce")
    if isinstance(nonce, int) and not isinstance(nonce, bool) and nonce > 0:
        return nonce
    return _AUTO_NONCE


def _order_expiry_for_ioc() -> int:
    """The venue-required order expiry for an IOC order.

    Deliberately NOT derived from the request's ``expires_at`` / ``order_expiry``:
    that value bounds how long the SIGNER REQUEST is valid (gate 3), which is a
    different thing from the venue's order-expiry field. Conflating them is what
    made every create_order fail to sign.
    """
    return _IOC_ORDER_EXPIRY


async def _submit_via_sdk(resolved: _ResolvedOrder) -> dict[str, Any]:
    """Build the official :class:`SignerClient`, sign the typed order with the
    official ``sign_create_order`` / ``sign_cancel_order``, and submit via the SDK.

    The private key is read transiently HERE and passed only into the SDK
    constructor; it never leaves this function (not in the response, not in a log,
    not in an exception). The returned dict is a typed venue-submission ack that
    carries ONLY public transaction data (a tx hash + status), never a key,
    signature-secret, or a synthesized venue order index.
    """
    # Resolve the signing key FIRST (env key wins; else durable custody for the
    # resolved slot), fail-closed BEFORE the SDK is even imported. Held only
    # transiently and passed straight to the SDK constructor below.
    api_key = _resolve_signing_key(resolved)  # never stored / returned / logged

    # Endpoint profile + signing-domain chain id from the SINGLE source of truth the
    # readiness probe also uses (no duplicated chain-id literals). Only a fully
    # cleared request reaches here, but defend in depth: an unresolved binding fails
    # closed (503) rather than signing against an unknown venue/chain.
    _profile_name, chain_id, api_url = _endpoint_binding(_configured_environment())
    if not api_url or chain_id is None:
        raise HTTPException(status_code=503, detail="environment profile unavailable")

    try:
        # Lazy import so no fail-closed path ever depends on the SDK being importable.
        from lighter.signer_client import SignerClient

        client = SignerClient(
            url=api_url,
            account_index=resolved.account_index,
            api_private_keys={resolved.api_key_index: api_key},
            chain_id=chain_id,
        )
    finally:
        api_key = ""  # drop the reference promptly

    payload = resolved.payload
    if resolved.operation == "create_order":
        is_ask = str(payload.get("side", "")).lower() == "sell"
        base_amount = _to_int_scaled(
            payload.get("quantity", "0"), _scale_decimals("PURP_LIGHTER_SIZE_DECIMALS")
        )
        price = _to_int_scaled(
            payload.get("limit_price", "0"), _scale_decimals("PURP_LIGHTER_PRICE_DECIMALS")
        )
        nonce = _venue_nonce(payload)
        signed = client.sign_create_order(
            market_index=resolved.market_index,
            client_order_index=_client_order_index(payload),
            base_amount=base_amount,
            price=price,
            is_ask=is_ask,
            # marketable_limit == a LIMIT order with IMMEDIATE_OR_CANCEL time-in-force.
            order_type=SignerClient.ORDER_TYPE_LIMIT,
            time_in_force=SignerClient.ORDER_TIME_IN_FORCE_IMMEDIATE_OR_CANCEL,
            reduce_only=bool(payload.get("reduce_only", False)),
            order_expiry=_order_expiry_for_ioc(),
            nonce=nonce,
            api_key_index=resolved.api_key_index,
        )
    else:  # cancel_order — allowlist guarantees only create/cancel reach here
        order_index_raw = payload.get("venue_order_id")
        try:
            order_index = int(order_index_raw)
        except (TypeError, ValueError) as exc:
            raise HTTPException(
                status_code=400, detail="cancel requires a numeric venue_order_id"
            ) from exc
        nonce = _venue_nonce(payload)
        signed = client.sign_cancel_order(
            market_index=resolved.market_index,
            order_index=order_index,
            nonce=nonce,
            api_key_index=resolved.api_key_index,
        )

    tx_type, tx_info, tx_hash, err = signed
    if err:
        # A sign failure means NOTHING was transmitted. Surface a server error with
        # a sanitized reason (never the underlying key/signature material).
        raise HTTPException(status_code=502, detail="signer sign step failed")

    try:
        resp = await client.send_tx(tx_type=tx_type, tx_info=tx_info)
    except HTTPException:
        raise
    except Exception as exc:  # transport / venue error -> reconcile (never a fill)
        raise HTTPException(status_code=502, detail="venue submission failed") from exc

    return _venue_ack(resolved.operation, tx_hash, resp)


def _venue_ack(operation: str, tx_hash: Any, resp: Any) -> dict[str, Any]:
    """Shape the SDK submission result into a typed, secret-free venue ack.

    Deliberately carries NO numeric venue order index: on Lighter the order index
    is assigned by the sequencer and learned via reconciliation, so this ack is
    syntactic acceptance only. It never fabricates a fill or an order id.
    """
    code = getattr(resp, "code", None)
    resp_tx_hash = getattr(resp, "tx_hash", None)
    return {
        "status": "submitted",
        "operation": operation,
        "code": code,
        # Public transaction hash(es) only — safe to surface, never a secret.
        "submission_tx_hash": resp_tx_hash if resp_tx_hash is not None else tx_hash,
        # Explicitly no synthesized venue_order_id: reconciliation resolves it.
        "requires_reconciliation": True,
    }


@app.post("/v1/order")
async def sign_order(
    req: OrderRequest, x_internal_token: str | None = Header(default=None)
) -> dict[str, Any]:
    _auth(x_internal_token)
    resolved = sign_order_logic(req, now_ms=int(time.time() * 1000))
    return await _submit_via_sdk(resolved)


# --------------------------------------------------------------------------- #
# API-key GENERATION — PRIVATE, fail-closed keypair provisioning.
#
# Generates a Lighter API keypair INSIDE this isolated signer and returns ONLY
# the public key + a short fingerprint. The freshly generated PRIVATE key is
# retained in a SEPARATE opaque per-process store and is NEVER serialized,
# returned, logged, or embedded in an error — the SAME "no private key ever
# leaves / is logged" invariant that governs ``/v1/order``.
#
# NOTE: the per-process stores below are acceptable for THIS increment. No real
# registration or order submission consumes a generated key yet, so there is no
# durability or cross-process requirement; a persistent, access-controlled key
# vault is a later, explicitly-authorized increment. A restart simply discards
# the (unused) private key and the next call regenerates a fresh keypair.
# --------------------------------------------------------------------------- #

_keygen_log = logging.getLogger("purp_lighter_signer.keygen")

# Forbidden field-name tokens for the OUTGOING keygen response. Mirrors the
# API-side backend's refusal contract so the signer can never emit a response the
# caller would (rightly) reject — and, defensively, can never leak a private key
# through a mis-named field.
_FORBIDDEN_RESPONSE_TOKENS: tuple[str, ...] = (
    "private",
    "secret",
    "seed",
    "mnemonic",
    "privkey",
    "priv_key",
    "privatekey",
    "export",
)

# Public response material only (public_key + fingerprint), keyed by slot. Safe to
# surface; this is what a repeat call replays for idempotency.
_GENERATED_KEYS: dict[tuple[int, int], dict[str, Any]] = {}
# OPAQUE private-key store, kept deliberately SEPARATE from _GENERATED_KEYS so no
# response-shaping code path can ever reach it. Never serialized, returned, or
# logged.
_GENERATED_PRIVATE_KEYS: dict[tuple[int, int], str] = {}


class GenerateApiKeyRequest(BaseModel):
    account_index: int
    api_key_index: int


def _sdk_generate_keypair() -> tuple[str, str]:
    """Generate a fresh Lighter API keypair via the OFFICIAL SDK.

    Returns ``(private_key_hex, public_key_hex)``.

    SDK symbol: ``lighter.signer_client.create_api_key`` — the module-level helper
    that invokes the native signer's ``GenerateAPIKey()`` and returns
    ``(private_key_str, public_key_str, error)``. Imported LAZILY inside this seam
    so no fail-closed path ever depends on the native SDK being importable, exactly
    like ``_submit_via_sdk``. Tests monkeypatch this seam.
    """
    from lighter.signer_client import create_api_key

    private_key, public_key, err = create_api_key()
    if err:
        # A sanitized reason only — never the underlying key/native error detail.
        raise HTTPException(status_code=502, detail="api key generation failed")
    if not isinstance(private_key, str) or not private_key or not isinstance(
        public_key, str
    ) or not public_key:
        raise HTTPException(status_code=502, detail="api key generation returned no key")
    return private_key, public_key


def _assert_response_public_only(body: dict[str, Any]) -> None:
    """Fail-closed if any OUTGOING field name suggests private-key material.

    Raises 500 (never leaks the offending value) so a coding mistake that placed a
    secret-looking field in the response can never reach the caller.
    """
    for key in body:
        lowered = str(key).lower()
        for token in _FORBIDDEN_RESPONSE_TOKENS:
            if token in lowered:
                raise HTTPException(
                    status_code=500, detail="response failed secret-hygiene check"
                )


@app.post("/v1/generate-api-key")
def generate_api_key(
    req: GenerateApiKeyRequest, x_internal_token: str | None = Header(default=None)
) -> dict[str, Any]:
    """Generate (or idempotently replay) a Lighter API keypair for one slot.

    Fail-closed gate ordering (auth FIRST, fence before any key is materialized):

      1. auth               -> 401 (same internal-token posture as /v1/order)
      2. request validity    -> 400 (api_key_index must be non-negative)
      3. index fencing        -> 403 (account/api-key must match this signer's OWN
                                 configured fence; a misrouted request can never
                                 provision for a different slot)

    On first call for a slot the keypair is generated via the official SDK; the
    public key + fingerprint are retained for idempotent replay and the private key
    is placed in the opaque store. A repeat call replays the SAME public material
    with ``created=false`` and NEVER regenerates or re-touches the private key.
    """
    # (1) auth FIRST — identical posture to /v1/order (missing/wrong token -> 401).
    _auth(x_internal_token)
    # (2) basic request validity.
    if req.api_key_index < 0:
        raise HTTPException(status_code=400, detail="api_key_index must be non-negative")
    # (3) index fencing: a misrouted request can never provision for another slot.
    fence = _fence()
    if fence.account_index is not None and req.account_index != fence.account_index:
        raise HTTPException(status_code=403, detail="account_index outside signer fence")
    if fence.api_key_index is not None and req.api_key_index != fence.api_key_index:
        raise HTTPException(status_code=403, detail="api_key_index outside signer fence")

    if custody.durable_custody_enabled():
        # (4a) DURABLE custody path: envelope-encrypt the private key onto the
        # signer-only volume so a restart / redeploy recovers the SAME key. Every
        # failure mode fails CLOSED (503) — never a plaintext fallback.
        try:
            store = custody.build_key_store()
        except custody.CustodyError as exc:
            raise HTTPException(status_code=503, detail="durable custody unavailable") from exc
        custody_slot = custody.Slot(
            account_index=req.account_index, api_key_index=req.api_key_index
        )
        try:
            existing_material = store.load_public(custody_slot)
        except custody.CustodyError as exc:
            raise HTTPException(status_code=503, detail="custody unreadable") from exc
        if existing_material is not None:
            # Idempotent replay from durable storage: identical public material, no
            # regeneration, and the private key is never touched.
            created = False
            public_key = existing_material.public_key
            fingerprint = existing_material.fingerprint
        else:
            # (4b) generate via the official SDK, then persist the envelope. The
            # plaintext private key lives only transiently in this local and is
            # dropped promptly; the store writes only ciphertext.
            private_key, public_key = _sdk_generate_keypair()
            try:
                material = store.create(
                    custody_slot, private_key=private_key, public_key=public_key
                )
            except custody.CustodyError as exc:
                # A concurrent first-time create for this slot lost the atomic
                # os.link race (the winner's key is already durable). Re-read and
                # replay the winner's PUBLIC material — idempotent, no second key,
                # no blind retry. Only a genuine write failure surfaces 503.
                try:
                    raced = store.load_public(custody_slot)
                except custody.CustodyError:
                    raced = None
                if raced is None:
                    raise HTTPException(
                        status_code=503, detail="custody write refused"
                    ) from exc
                created = False
                public_key = raced.public_key
                fingerprint = raced.fingerprint
            else:
                created = True
                public_key = material.public_key
                fingerprint = material.fingerprint
            finally:
                private_key = ""
    else:
        # In-memory (per-process) custody — unchanged legacy behavior.
        slot = (req.account_index, req.api_key_index)
        existing = _GENERATED_KEYS.get(slot)
        if existing is not None:
            # Idempotent replay: identical public material, no regeneration.
            created = False
            public_key = existing["public_key"]
            fingerprint = existing["fingerprint"]
        else:
            # (4) generate via the official SDK (lazy import inside the seam).
            private_key, public_key = _sdk_generate_keypair()
            fingerprint = hashlib.sha256(public_key.encode()).hexdigest()[:16]
            # Retain the private key in the OPAQUE store ONLY, then drop the local
            # reference promptly. It is never read back on any response path.
            _GENERATED_PRIVATE_KEYS[slot] = private_key
            private_key = ""
            _GENERATED_KEYS[slot] = {"public_key": public_key, "fingerprint": fingerprint}
            created = True

    body = {
        "account_index": req.account_index,
        "api_key_index": req.api_key_index,
        "public_key": public_key,
        "fingerprint": fingerprint,
        "created": created,
        "service": SERVICE_ID,
    }
    # (5) fail-closed secret-hygiene scan on the OUTGOING body before it leaves.
    _assert_response_public_only(body)
    # Log ONLY non-secret coordinates + the created flag — never the private key.
    _keygen_log.info(
        "generate_api_key account_index=%s api_key_index=%s created=%s",
        req.account_index,
        req.api_key_index,
        created,
    )
    return body


# --------------------------------------------------------------------------- #
# ChangePubKey PAYLOAD — build the api-key REGISTRATION message INSIDE the signer.
#
# The native ``SignChangePubKey`` signs the transaction's L2 ``Sig`` field with the
# private key the FFI client is bound to. That key MUST therefore be the REAL
# custodied key being registered — never a throwaway. This endpoint binds the
# signer's OWN custodied private key for the requested slot, signs, and returns ONLY
# the public payload (tx_type, tx_info with an EMPTY ``L1Sig``, and the
# message_to_sign). The API adds the owner's L1 signature (Privy) and submits — so
# neither side can register a key alone (split custody). Nothing is submitted here.
#
# The endpoint does NOT accept a public key: it uses the PUBLIC half of its own
# custodied key for that slot, so it can never be asked to register someone else's
# key. The private key is materialized transiently (like ``_submit_via_sdk``) and
# dropped promptly; it is never returned, logged, or embedded in an error.
# --------------------------------------------------------------------------- #
class ChangePubKeyPayloadRequest(BaseModel):
    account_index: int
    api_key_index: int
    nonce: int
    skip_nonce: int = 0


def _build_change_pub_key_payload(req: "ChangePubKeyPayloadRequest") -> dict[str, Any]:
    """Bind the OWN custodied key and build the native ChangePubKey payload.

    Reached only after every fail-closed gate has passed. Mirrors ``_submit_via_sdk``:
    the private key is read transiently, passed only into the native ``CreateClient``
    bind, then dropped; every returned native pointer is ``decode_and_free``'d.
    """
    # Endpoint profile + signing-domain chain id from the SINGLE source of truth the
    # readiness probe and _submit_via_sdk also use (no duplicated chain-id literals).
    _profile_name, chain_id, api_url = _endpoint_binding(_configured_environment())
    if not api_url or chain_id is None:
        raise HTTPException(status_code=503, detail="environment profile unavailable")

    slot = custody.Slot(
        account_index=req.account_index, api_key_index=req.api_key_index
    )
    try:
        store = custody.build_key_store()
        material = store.load_public(slot)
    except custody.CustodyError as exc:
        raise HTTPException(status_code=503, detail="custody unreadable") from exc
    if material is None or not material.public_key:
        # The custody key MUST exist for this slot: the message registers THIS
        # signer's OWN public key, never one supplied by the caller.
        raise HTTPException(status_code=503, detail="no custody key for slot")
    new_public_key = material.public_key

    try:
        priv = store.load_secret(slot)  # transient; never returned / logged / raised
    except custody.CustodyError as exc:
        raise HTTPException(status_code=503, detail="signing key unavailable") from exc

    try:
        # Lazy import so no fail-closed path depends on the native SDK importing.
        from lighter.signer_client import decode_and_free, get_signer

        signer = get_signer()
        # Bind the FFI client to the REAL custodied key: the native SignChangePubKey
        # signs the L2 Sig with THIS key, proving possession of the key being
        # registered (the bug was binding a throwaway key here).
        err_ptr = signer.CreateClient(
            api_url.encode("utf-8"),
            priv.encode("utf-8"),
            int(chain_id),
            int(req.api_key_index),
            int(req.account_index),
        )
    finally:
        priv = ""  # drop the private key reference promptly

    bind_err = decode_and_free(err_ptr)
    if bind_err:
        raise HTTPException(status_code=502, detail="native CreateClient failed")

    result = signer.SignChangePubKey(
        ctypes.c_char_p(new_public_key.encode("utf-8")),
        ctypes.c_uint8(int(req.skip_nonce)),
        ctypes.c_longlong(int(req.nonce)),
        ctypes.c_int(int(req.api_key_index)),
        ctypes.c_longlong(int(req.account_index)),
    )
    # Decode + free EVERY pointer (the native runtime owns the memory).
    err_str = decode_and_free(result.err)
    tx_info_str = decode_and_free(result.txInfo)
    _tx_hash = decode_and_free(result.txHash)
    message_to_sign = decode_and_free(result.messageToSign)

    if err_str:
        raise HTTPException(status_code=502, detail="native SignChangePubKey failed")
    if not tx_info_str or not message_to_sign:
        raise HTTPException(
            status_code=502, detail="native SignChangePubKey returned no message"
        )

    body = {
        "tx_type": int(result.txType),
        # tx_info carries an EMPTY L1Sig; the API adds the owner's L1 signature.
        "tx_info": tx_info_str,
        "message_to_sign": message_to_sign,
        "account_index": req.account_index,
        "api_key_index": req.api_key_index,
    }
    # Fail-closed secret-hygiene scan on the OUTGOING body (same audit as keygen).
    _assert_response_public_only(body)
    return body


@app.post("/v1/change-pub-key-payload")
def change_pub_key_payload(
    req: ChangePubKeyPayloadRequest, x_internal_token: str | None = Header(default=None)
) -> dict[str, Any]:
    """Build the ChangePubKey registration payload for THIS signer's OWN key.

    Fail-closed gate ordering (identical posture to /v1/order + /v1/generate-api-key):

      1. auth                    -> 401 (same internal-token posture)
      2. index fencing            -> 403 (account/api-key must match this signer's OWN
                                    configured fence; a misrouted request can never
                                    build a payload for a different slot)
      3. environment binding armed -> 503 (unarmed mainnet / invalid binding)
      4. custody key present       -> 503 (the OWN custodied key for this slot must
                                    exist; the message registers that public key)

    Returns ONLY the public payload (tx_type, tx_info with an empty L1Sig, and
    message_to_sign). Never submits anything to the venue.
    """
    # (1) auth FIRST — identical posture to /v1/order (missing/wrong token -> 401).
    _auth(x_internal_token)
    # (2) index fencing: a misrouted request can never build for another slot.
    fence = _fence()
    if fence.account_index is not None and req.account_index != fence.account_index:
        raise HTTPException(status_code=403, detail="account_index outside signer fence")
    if fence.api_key_index is not None and req.api_key_index != fence.api_key_index:
        raise HTTPException(status_code=403, detail="api_key_index outside signer fence")
    # (3) environment binding must be usable (testnet, or armed mainnet).
    if not _environment_bound_and_armed():
        raise HTTPException(status_code=503, detail=ENVIRONMENT_BINDING_UNARMED)
    # (4) the OWN custodied key for this slot must exist (public + private material).
    if not _custody_signing_key_present(req.account_index, req.api_key_index):
        raise HTTPException(status_code=503, detail="no custody key for slot")
    return _build_change_pub_key_payload(req)


# --------------------------------------------------------------------------- #
# AUTH-TOKEN minting — short-lived READ credential for authenticated venue GETs.
#
# The Lighter REST read endpoints that expose account-private data (e.g.
# ``GET /api/v1/accountActiveOrders``) require an auth token: without it the venue
# returns ``20001 invalid param : auth query param and Authorization header are
# empty``. That token is produced ONLY by the SDK's
# ``SignerClient.create_auth_token_with_expiry``, which needs the API PRIVATE KEY —
# which lives ONLY in this isolated signer. So a read-only consumer (the emergency
# controller) asks THIS endpoint to mint a short-lived token; the private key never
# leaves the signer.
#
# The token is a short-lived READ credential, NOT key material, but the same
# fail-closed posture as ``/v1/change-pub-key-payload`` still applies: internal-token
# auth, index fencing, environment-binding armed, and a resolvable signing key — and
# the outgoing body still passes the public-only secret-hygiene audit. The token is
# never logged. Nothing is submitted to the venue.
# --------------------------------------------------------------------------- #

#: Default token lifetime (matches the SDK's own DEFAULT_10_MIN_AUTH_EXPIRY intent)
#: and a sane hard ceiling so a caller can never request a long-lived credential.
_DEFAULT_AUTH_DEADLINE_SECONDS = 600
_MAX_AUTH_DEADLINE_SECONDS = 3600


class AuthTokenRequest(BaseModel):
    account_index: int
    api_key_index: int
    deadline_seconds: int | None = None


def _clamp_auth_deadline(deadline_seconds: int | None) -> int:
    """Clamp the requested token lifetime into ``[1, _MAX_AUTH_DEADLINE_SECONDS]``.

    ``None`` / non-positive falls back to the default; anything above the ceiling is
    capped so a caller can never mint a long-lived read credential.
    """
    if deadline_seconds is None or deadline_seconds <= 0:
        return _DEFAULT_AUTH_DEADLINE_SECONDS
    return min(int(deadline_seconds), _MAX_AUTH_DEADLINE_SECONDS)


async def _build_auth_token(req: "AuthTokenRequest") -> dict[str, Any]:
    """Mint a short-lived Lighter auth token for THIS signer's fenced slot.

    ASYNC because ``SignerClient.__init__`` constructs an aiohttp connector,
    which requires a RUNNING event loop. A sync FastAPI route is executed in a
    worker thread with no loop, so constructing the client there raises
    ``RuntimeError: no running event loop`` -- observed in production as a 500
    from this endpoint. ``/v1/order`` is async for the same reason.

    Reached only after every fail-closed gate has passed. Mirrors ``_submit_via_sdk``:
    the private key is read transiently (env key OR durable custody for the slot via
    :func:`_resolve_signing_key`), passed only into the SDK constructor, then dropped.
    The returned token is a READ credential only; NOTHING is submitted to the venue.
    """
    # Endpoint profile + signing-domain chain id from the SINGLE source of truth the
    # readiness probe and _submit_via_sdk also use (no duplicated chain-id literals).
    _profile_name, chain_id, api_url = _endpoint_binding(_configured_environment())
    if not api_url or chain_id is None:
        raise HTTPException(status_code=503, detail="environment profile unavailable")

    deadline = _clamp_auth_deadline(req.deadline_seconds)
    # Reuse the shared resolve path (env key wins, else durable custody for the slot);
    # a _ResolvedOrder is the shape it expects — only its indices are read.
    resolved = _ResolvedOrder(
        operation="auth_token",
        account_index=req.account_index,
        api_key_index=req.api_key_index,
        market_index=0,
        payload={},
    )
    api_key = _resolve_signing_key(resolved)  # transient; never returned / logged

    now_s = int(time.time())
    try:
        # Lazy import so no fail-closed path ever depends on the SDK being importable.
        from lighter.signer_client import SignerClient

        client = SignerClient(
            url=api_url,
            account_index=req.account_index,
            api_private_keys={req.api_key_index: api_key},
            chain_id=chain_id,
        )
    finally:
        api_key = ""  # drop the private key reference promptly

    auth_token, err = client.create_auth_token_with_expiry(
        deadline, timestamp=now_s, api_key_index=req.api_key_index
    )
    if err or not auth_token or not isinstance(auth_token, str):
        # A sanitized reason only — never the underlying key/native error detail.
        raise HTTPException(status_code=502, detail="auth token generation failed")

    body = {
        # The short-lived READ credential. Never logged; scanned below.
        "auth_token": auth_token,
        "expires_at_ms": (now_s + deadline) * 1000,
        "account_index": req.account_index,
        "api_key_index": req.api_key_index,
    }
    # Fail-closed secret-hygiene scan on the OUTGOING body (same audit as keygen):
    # the token is a read credential, but no PRIVATE key material may ever escape.
    _assert_response_public_only(body)
    return body


@app.post("/v1/auth-token")
async def auth_token(
    req: AuthTokenRequest, x_internal_token: str | None = Header(default=None)
) -> dict[str, Any]:
    """Mint a short-lived Lighter READ auth token for THIS signer's fenced slot.

    Fail-closed gate ordering (identical posture to /v1/change-pub-key-payload):

      1. auth                    -> 401 (same internal-token posture)
      2. index fencing            -> 403 (account/api-key must match this signer's OWN
                                    configured fence; a misrouted request can never
                                    mint a token for a different slot)
      3. environment binding armed -> 503 (unarmed mainnet / invalid binding)
      4. signing key resolvable    -> 503 (env key, or a durable custody key for the
                                    slot; the secret itself is read transiently below)

    Returns ONLY ``{auth_token, expires_at_ms, account_index, api_key_index}``. The
    token is never logged. Never submits anything to the venue.
    """
    # (1) auth FIRST — identical posture to /v1/order (missing/wrong token -> 401).
    _auth(x_internal_token)
    # (2) index fencing: a misrouted request can never mint a token for another slot.
    fence = _fence()
    if fence.account_index is not None and req.account_index != fence.account_index:
        raise HTTPException(status_code=403, detail="account_index outside signer fence")
    if fence.api_key_index is not None and req.api_key_index != fence.api_key_index:
        raise HTTPException(status_code=403, detail="api_key_index outside signer fence")
    # (3) environment binding must be usable (testnet, or armed mainnet).
    if not _environment_bound_and_armed():
        raise HTTPException(status_code=503, detail=ENVIRONMENT_BINDING_UNARMED)
    # (4) a signing key must be resolvable for this slot (env key OR durable custody).
    if not _signing_key_available(req.account_index, req.api_key_index):
        raise HTTPException(status_code=503, detail="no api key configured")
    return await _build_auth_token(req)


# There is deliberately NO /sign_bytes and NO generic SDK endpoint.
