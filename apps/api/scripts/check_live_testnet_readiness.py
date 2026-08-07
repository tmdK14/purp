"""Read-only Plan 6A live-testnet credential / venue readiness probe.

Prints one SANITIZED readiness line per prerequisite check (``PASS`` / ``FAIL``
/ ``UNKNOWN`` plus a short reason) followed by a final
``RESULT: READY|NOT-READY`` line. The process exits ``0`` only when *every*
prerequisite passes; any ``FAIL`` or ``UNKNOWN`` yields a nonzero exit.

Canonical location
------------------
This is the canonical implementation. It lives under ``apps/api/scripts`` so it
ships inside the API container image: the deployed layout is ``WORKDIR /app``
containing ``app/``, ``scripts/`` (== ``apps/api/scripts``), ``alembic/`` and
``build_info.json``. The repo-root ``scripts/check_live_testnet_readiness.py``
is a thin delegating shim onto this module so existing callers / CI keep
working. The sys.path / ``build_info.json`` bootstrap below therefore resolves
both layouts (repo: ``apps/api/scripts/x.py`` and container: ``/app/scripts/x.py``).

Design notes
------------
* This module never mutates anything. The real probe performs only read-only
  HTTP/JSON-RPC requests against public Robinhood-Chain testnet endpoints and
  the sanitized, unauthenticated API/signer health surfaces.
* All venue/HTTP access is funnelled through an injected ``probe`` object
  (:class:`HttpProbe` in production, a fake in tests) so the logic in
  :func:`run_readiness` can be exercised with canned responses and never
  touches the network under test.
* Settings are read defensively via ``getattr(settings, name, default)`` and a
  small set of environment-variable fallbacks. This module deliberately does
  **not** import any not-yet-added config attribute directly, and it never
  reads or prints a private key, signature, or secret token.
* Every check degrades gracefully: a probe exception is caught and rendered as
  ``UNKNOWN`` (unreachable) or, for fail-closed safety counts, ``FAIL`` -- it
  never propagates. Missing *canonical contract fields* on a reachable 200
  response FAIL (fail closed): a live-trading gate never fabricates a PASS.

Verified facts (docs/live-trading/plan6a-phase3-verified-facts.md):
    RH testnet EVM chain id 46630 (eth_chainId @ rpc.testnet.chain.robinhood.com)
    Lighter RH-testnet API https://api.rh-testnet.lighter.xyz/api/v1
    Signing-domain chain id 300 (ROBINHOOD_TESTNET endpoint profile)
    USDG collateral token 0x581f62c0901d4dce2553cb6140dBb4CeE533d834 (6dp)
    ZkLighter deposit 0x8413Cd5B9856B6D156A8A1066D778885FeaE38F8
    Faucet 0xE831a22E1b09D2F25dae664BAe2EA45F8e257dd0
"""
from __future__ import annotations

import json
import os
import re
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterable, Optional, Protocol

# ---------------------------------------------------------------------------
# Make ``app`` importable in BOTH layouts.
#   repo:      apps/api/scripts/x.py -> parents[1] == apps/api   (contains app/)
#   container: /app/scripts/x.py     -> parents[1] == /app       (contains app/)
# In both, ``parents[1]`` is the API *service root* (the dir holding ``app/``
# and ``build_info.json``); ``parents[2]`` is the repo/deploy root.
# ---------------------------------------------------------------------------
_APP_SERVICE_ROOT = Path(__file__).resolve().parents[1]
# Repo/deploy root == the service root's grandparent (repo: ``<repo>/apps/api``
# -> ``<repo>``). ``.parent`` is IndexError-safe at the filesystem root, so in
# the container (``/app`` -> ``/``) this simply yields a root that has no
# ``scripts/`` -> the no-paper check falls back to attestation mode.
_DEPLOY_ROOT = _APP_SERVICE_ROOT.parent.parent
if _APP_SERVICE_ROOT.is_dir() and str(_APP_SERVICE_ROOT) not in sys.path:
    sys.path.insert(0, str(_APP_SERVICE_ROOT))

try:  # endpoint profile is a dependency-light, credential-free module.
    from app.venues.lighter.endpoint_profile import (
        endpoint_profile,
        signing_domain_chain_id,
    )
except Exception:  # pragma: no cover - fall back to verified constants.
    endpoint_profile = None  # type: ignore[assignment]
    signing_domain_chain_id = None  # type: ignore[assignment]


# ---------------------------------------------------------------------------
# Verified constants.
# ---------------------------------------------------------------------------
RH_RPC_URL = "https://rpc.testnet.chain.robinhood.com"
RH_CHAIN_ID = 46630
SIGNING_CHAIN_ID = 300
_FALLBACK_LIGHTER_API = "https://api.rh-testnet.lighter.xyz"
USDG_TOKEN = "0x581f62c0901d4dce2553cb6140dBb4CeE533d834"
ZKLIGHTER_DEPOSIT = "0x8413Cd5B9856B6D156A8A1066D778885FeaE38F8"
FAUCET = "0xE831a22E1b09D2F25dae664BAe2EA45F8e257dd0"
APIKEY_NOT_FOUND_CODE = 21109

# Pinned SDK / native-signer facts (docs/live-trading/plan6a-phase3-verified-facts.md
# and apps/api/requirements-execution.txt). Sanitized values only.
LIGHTER_SDK_VERSION = "1.1.2"
LIGHTER_SDK_DISTRIBUTION = "lighter-sdk"
LIGHTER_SDK_WHEEL_SHA256 = "3e24211acd06081001e39dece2fa1f10e69405908272a51ce5d70f284175b5a0"
ROBINHOOD_TESTNET_PROFILE_NAME = "robinhood_testnet"
# Fresh-heartbeat threshold for the worker health surface (seconds).
WORKER_HEARTBEAT_MAX_AGE_S = 300.0
# Accept either the linux-amd64 .so or the windows-amd64 .dll signer hash.
NATIVE_SIGNER_SHA256 = frozenset({
    "e18ff6bad3b49c4fc17c2a9bbf0fba8430f6be84bcc4abbe35a2e2f4641963f9",  # linux-amd64
    "6e5ede71ecc3f74002752421f823d9493459ade7f6e01b37539b5be4c4299b66",  # windows-amd64
})
# ERC-20 selectors for on-chain USDG balance / allowance reads (read-only eth_call).
_ERC20_BALANCE_OF = "0x70a08231"
_ERC20_ALLOWANCE = "0xdd62ed3e"
# A signer base url must resolve to a private/internal host, never a public domain.
_PRIVATE_HOST_SUFFIXES = (".internal", ".railway.internal", ".local", ".svc", ".cluster.local")
_PRIVATE_HOST_EXACT = ("localhost", "127.0.0.1", "::1", "0.0.0.0")

PASS = "PASS"
FAIL = "FAIL"
UNKNOWN = "UNKNOWN"

_SHA40_RE = re.compile(r"[0-9a-fA-F]{40}")


def _is_sha40(value: Any) -> bool:
    return isinstance(value, str) and bool(_SHA40_RE.fullmatch(value))


def lighter_api_v1() -> str:
    base = _FALLBACK_LIGHTER_API
    if endpoint_profile is not None:
        try:
            base = endpoint_profile("testnet").api_url
        except Exception:
            base = _FALLBACK_LIGHTER_API
    return base.rstrip("/") + "/api/v1"


def _build_info_path() -> Path:
    """Deployed ``build_info.json`` path (``parents[1]/build_info.json``).

    Overridable via ``PURP_BUILD_INFO_PATH`` for tests / alternate archives.
    """
    override = os.environ.get("PURP_BUILD_INFO_PATH")
    if override:
        return Path(override)
    return _APP_SERVICE_ROOT / "build_info.json"


# ---------------------------------------------------------------------------
# Data types.
# ---------------------------------------------------------------------------
@dataclass(frozen=True, slots=True)
class Check:
    name: str
    status: str  # PASS | FAIL | UNKNOWN
    reason: str


@dataclass(frozen=True, slots=True)
class ProbeResponse:
    """Uniform HTTP response shape shared by the real and fake probes."""

    status_code: int
    body: Any = None

    def json(self) -> Any:
        return self.body


class Probe(Protocol):
    """Injected read-only transport. Tests provide a canned implementation."""

    def get(self, url: str, params: Optional[dict[str, Any]] = None) -> ProbeResponse: ...

    def rpc(self, url: str, method: str, params: list[Any]) -> Any: ...


@dataclass(slots=True)
class ReadinessConfig:
    owner_address: Optional[str] = None
    api_key_index: Optional[int] = None
    signer_base_url: Optional[str] = None
    submission_enabled: Optional[bool] = None
    api_base_url: Optional[str] = None
    worker_health_url: Optional[str] = None


# ---------------------------------------------------------------------------
# Sanitization helpers. No secret should ever survive these.
# ---------------------------------------------------------------------------
_ADDR_RE = re.compile(r"0x[0-9a-fA-F]{40}(?![0-9a-fA-F])")
_LONG_HEX_RE = re.compile(r"0x[0-9a-fA-F]{64,}")


def mask_address(addr: Optional[str]) -> str:
    if not addr:
        return "<none>"
    addr = str(addr)
    if _ADDR_RE.fullmatch(addr) or (addr.startswith("0x") and len(addr) >= 12):
        return addr[:6] + "..." + addr[-4:]
    return addr


def scrub(text: str) -> str:
    """Redact anything that could carry a secret before it is printed."""

    # Order matters: redact private-key / signature-length blobs first, then
    # mask ordinary 20-byte addresses.
    text = _LONG_HEX_RE.sub("0x<redacted>", text)
    text = _ADDR_RE.sub(lambda m: m.group(0)[:6] + "..." + m.group(0)[-4:], text)
    return text


# ---------------------------------------------------------------------------
# Config loading (getattr-only; tolerant of not-yet-added keys).
# ---------------------------------------------------------------------------
_OWNER_ATTRS = (
    "live_testnet_owner_address",
    "lighter_owner_address",
    "rh_testnet_owner_address",
    "live_owner_address",
    "agent_live_owner_address",
)
_OWNER_ENV = (
    "PURP_LIVE_TESTNET_OWNER_ADDRESS",
    "PURP_LIGHTER_OWNER_ADDRESS",
    "LIGHTER_OWNER_ADDRESS",
    "LIVE_TESTNET_OWNER_ADDRESS",
)
_APIKEY_IDX_ATTRS = (
    "lighter_api_key_index",
    "live_testnet_api_key_index",
    "rh_testnet_api_key_index",
    "api_key_index",
)
_APIKEY_IDX_ENV = (
    "PURP_LIGHTER_API_KEY_INDEX",
    "LIGHTER_API_KEY_INDEX",
)
_SIGNER_ATTRS = (
    "lighter_signer_base_url",
    "live_signer_base_url",
    "signer_base_url",
    "signer_url",
)
_SIGNER_ENV = (
    # ``PURP_SIGNER_URL`` is the alias carried by the deployed API service
    # (documented backward compatibility). Keep it in the fallback chain --
    # ``test_signer_url_env_alias_is_honored`` proves it is honored.
    "PURP_SIGNER_BASE_URL",
    "PURP_SIGNER_URL",
    "SIGNER_BASE_URL",
    "LIGHTER_SIGNER_BASE_URL",
)
_SUBMIT_ATTRS = (
    "live_submission_enabled",
    "lighter_submission_enabled",
    "agent_live_trading_enabled",
    "submission_enabled",
)
_SUBMIT_ENV = (
    "PURP_LIVE_SUBMISSION_ENABLED",
    "LIVE_SUBMISSION_ENABLED",
)
_API_BASE_ATTRS = (
    "live_api_base_url",
    "api_base_url",
    "public_api_base_url",
)
_API_BASE_ENV = (
    "PURP_LIVE_API_BASE_URL",
    "PURP_API_BASE_URL",
    "API_BASE_URL",
)
_WORKER_HEALTH_ATTRS = (
    "worker_health_url",
    "agent_worker_health_url",
)
_WORKER_HEALTH_ENV = (
    "PURP_WORKER_HEALTH_URL",
    "WORKER_HEALTH_URL",
)


def _get_settings() -> Any:
    try:
        from app.config import settings  # local import: avoids hard dependency.

        return settings
    except Exception:
        return None


def _first(settings: Any, attrs: Iterable[str], env: Iterable[str]) -> Optional[str]:
    for name in attrs:
        value = getattr(settings, name, None) if settings is not None else None
        if value not in (None, ""):
            return str(value)
    for name in env:
        value = os.environ.get(name)
        if value not in (None, ""):
            return str(value)
    return None


def _as_bool(value: Any) -> Optional[bool]:
    if value is None:
        return None
    if isinstance(value, bool):
        return value
    return str(value).strip().lower() in {"1", "true", "yes", "on"}


def load_config() -> ReadinessConfig:
    settings = _get_settings()
    owner = _first(settings, _OWNER_ATTRS, _OWNER_ENV)
    if not owner and settings is not None:
        # Fall back to the first entry of the live-beta allowlist, if any.
        allow = getattr(settings, "agent_live_beta_addresses", "") or ""
        first = next((p.strip() for p in str(allow).split(",") if p.strip()), None)
        owner = first

    idx_raw = _first(settings, _APIKEY_IDX_ATTRS, _APIKEY_IDX_ENV)
    api_key_index: Optional[int]
    try:
        api_key_index = int(idx_raw) if idx_raw is not None else None
    except (TypeError, ValueError):
        api_key_index = None

    signer = _first(settings, _SIGNER_ATTRS, _SIGNER_ENV)

    submit_raw: Any = _first(settings, _SUBMIT_ATTRS, _SUBMIT_ENV)
    if submit_raw is None and settings is not None:
        for name in _SUBMIT_ATTRS:
            raw = getattr(settings, name, None)
            if isinstance(raw, bool):
                submit_raw = raw
                break

    api_base = _first(settings, _API_BASE_ATTRS, _API_BASE_ENV)
    worker_health = _first(settings, _WORKER_HEALTH_ATTRS, _WORKER_HEALTH_ENV)

    return ReadinessConfig(
        owner_address=owner,
        api_key_index=api_key_index,
        signer_base_url=signer.rstrip("/") if signer else None,
        submission_enabled=_as_bool(submit_raw),
        api_base_url=api_base.rstrip("/") if api_base else None,
        worker_health_url=worker_health.rstrip("/") if worker_health else None,
    )


# ---------------------------------------------------------------------------
# Small structural helpers for tolerant JSON parsing.
# ---------------------------------------------------------------------------
def _find_first_list(body: Any, keys: Iterable[str]) -> Optional[list]:
    if isinstance(body, dict):
        for key in keys:
            value = body.get(key)
            if isinstance(value, list):
                return value
        for value in body.values():
            found = _find_first_list(value, keys)
            if found is not None:
                return found
    return None


def _find_first_value(body: Any, keys: Iterable[str]) -> Any:
    keyset = set(keys)
    if isinstance(body, dict):
        for key in body:
            if key in keyset and body[key] not in (None, ""):
                return body[key]
        for value in body.values():
            found = _find_first_value(value, keys)
            if found is not None:
                return found
    elif isinstance(body, list):
        for item in body:
            found = _find_first_value(item, keys)
            if found is not None:
                return found
    return None


def _contains_text(body: Any, needle: str) -> bool:
    needle = needle.lower()

    def walk(node: Any) -> bool:
        if isinstance(node, dict):
            return any(walk(v) for v in node.values())
        if isinstance(node, list):
            return any(walk(v) for v in node)
        return needle in str(node).lower()

    return walk(body)


def _to_float(value: Any) -> Optional[float]:
    if isinstance(value, bool):
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _to_int(value: Any) -> Optional[int]:
    """Strict-ish int coercion. ``bool`` is rejected (a count is never a flag)."""
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _pad_address(addr: str) -> str:
    return str(addr).lower().replace("0x", "").rjust(64, "0")


def _eth_call_uint(probe: Probe, to: str, data: str) -> Optional[int]:
    raw = probe.rpc(RH_RPC_URL, "eth_call", [{"to": to, "data": data}, "latest"])
    if raw in (None, "0x", ""):
        return None
    return int(str(raw), 16)


def _host_of(url: str) -> str:
    from urllib.parse import urlparse

    try:
        return (urlparse(url).hostname or "").lower()
    except Exception:
        return ""


def _is_private_host(host: str) -> bool:
    if not host:
        return False
    if host in _PRIVATE_HOST_EXACT:
        return True
    if any(host.endswith(sfx) for sfx in _PRIVATE_HOST_SUFFIXES):
        return True
    if host.startswith(("10.", "192.168.", "127.")):
        return True
    if host.startswith("172."):
        try:
            return 16 <= int(host.split(".")[1]) <= 31
        except (IndexError, ValueError):
            return False
    return False


def _installed_sdk_version() -> Optional[str]:
    try:
        from importlib.metadata import PackageNotFoundError, version
    except Exception:  # pragma: no cover
        return None
    for dist in ("lighter-sdk", "lighter_sdk", "lighter"):
        try:
            return version(dist)
        except PackageNotFoundError:
            continue
        except Exception:
            continue
    return None


# ---------------------------------------------------------------------------
# No-paper scan: two real evidence paths (repo scan; deployed attestation).
# ---------------------------------------------------------------------------
def _load_scan_module() -> Any:
    """Import ``scripts/scan_active_no_paper.py`` from the deploy/repo root.

    Present in a source checkout (``parents[2]/scripts``); ABSENT in the API
    container (which ships only ``apps/api/scripts`` as ``/app/scripts``), where
    the no-paper check falls back to the committed build attestation instead.
    """
    import importlib.util

    scan_path = _DEPLOY_ROOT / "scripts" / "scan_active_no_paper.py"
    if not scan_path.is_file():
        return None
    spec = importlib.util.spec_from_file_location("_readiness_scan_no_paper", scan_path)
    if spec is None or spec.loader is None:
        return None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _no_paper_repo() -> Optional[tuple[int, int]]:
    """Repo-mode scan. Returns ``(violation_count, files_scanned)`` or ``None``.

    ``None`` means the scanner is unavailable (deployed container) -- the caller
    then falls back to attestation mode. A scan that inspected ZERO files is not
    evidence of anything and is treated as unavailable by the caller.
    """
    module = _load_scan_module()
    if module is None:
        return None
    try:
        violations, files_scanned = module.scan_report()
    except Exception:
        return None
    return len(violations), int(files_scanned)


def _no_paper_attestation(build_info_path: Optional[Path] = None) -> Check:
    """Attestation-mode no-paper check. NEVER ``UNKNOWN`` (fail closed).

    Verifies the committed ``build_info.json`` records a clean scan over a
    non-empty file set AND that its recorded ``tree_sha256`` matches a fresh
    recompute of the deployed ``app/**/*.py`` tree (canonical algorithm in
    ``app.ops.artifact_hash``).
    """
    path = build_info_path if build_info_path is not None else _build_info_path()
    if not path.is_file():
        return Check("no_paper_scan", FAIL, "attestation build_info.json missing")
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except Exception as exc:  # noqa: BLE001
        return Check("no_paper_scan", FAIL, f"attestation build_info unreadable: {type(exc).__name__}")

    violations = data.get("no_paper_active_violations")
    files_scanned = data.get("no_paper_files_scanned")
    recorded_tree = data.get("tree_sha256")
    if violations is None or files_scanned is None or recorded_tree is None:
        return Check("no_paper_scan", FAIL, "attestation build_info has placeholder null values")
    if _to_int(violations) != 0:
        return Check("no_paper_scan", FAIL, f"attested {violations} active violation(s)")
    files_int = _to_int(files_scanned)
    if files_int is None or files_int <= 0:
        return Check("no_paper_scan", FAIL, "attestation reports zero files scanned")

    try:
        from app.ops.artifact_hash import tree_sha256
    except Exception as exc:  # noqa: BLE001
        return Check("no_paper_scan", FAIL, f"artifact hash module unavailable: {type(exc).__name__}")

    service_root = path.parent
    try:
        recomputed, count = tree_sha256(service_root)
    except Exception as exc:  # noqa: BLE001
        return Check("no_paper_scan", FAIL, f"artifact tree recompute error: {type(exc).__name__}")
    if count <= 0:
        return Check("no_paper_scan", FAIL, "recomputed artifact tree is empty")
    if recomputed != recorded_tree:
        return Check("no_paper_scan", FAIL, "attestation tree_sha256 mismatch")
    return Check("no_paper_scan", PASS, "attested 0 violations; artifact tree verified")


def _no_paper_check() -> Check:
    """Global active no-paper evidence. Repo scan first, then attestation."""
    repo = _no_paper_repo()
    if repo is not None:
        violations, files_scanned = repo
        if files_scanned > 0:
            if violations == 0:
                return Check("no_paper_scan", PASS, f"0 active violations in {files_scanned} files")
            return Check("no_paper_scan", FAIL, f"{violations} active paper violation(s)")
        # files_scanned == 0: a scan that inspected nothing is NOT evidence --
        # fall through to the committed attestation.
    return _no_paper_attestation()


# ---------------------------------------------------------------------------
# The readiness evaluation. Each check catches its own errors.
# ---------------------------------------------------------------------------
def run_readiness(
    probe: Probe, config: Optional[ReadinessConfig] = None
) -> tuple[bool, list[Check]]:
    """Evaluate every prerequisite using ``probe``. Never raises.

    Returns ``(ok, checks)`` where ``ok`` is ``True`` only when *all* checks
    are ``PASS`` (``UNKNOWN`` counts as not-ready).
    """

    cfg = config if config is not None else load_config()
    checks: list[Check] = []
    api_v1 = lighter_api_v1()
    owner = cfg.owner_address
    account_index: Optional[int] = None

    def add(name: str, status: str, reason: str) -> None:
        checks.append(Check(name, status, reason))

    def _execution() -> tuple[Optional[int], Any, Optional[Exception]]:
        """Fetch ``{api}/health/execution`` once. (status_code, body, exc)."""
        try:
            resp = probe.get(cfg.api_base_url + "/health/execution")
            return resp.status_code, resp.json(), None
        except Exception as exc:  # noqa: BLE001
            return None, None, exc

    # 1. Robinhood chain id -------------------------------------------------
    try:
        raw = probe.rpc(RH_RPC_URL, "eth_chainId", [])
        chain_id = int(str(raw), 16) if isinstance(raw, str) else int(raw)
        if chain_id == RH_CHAIN_ID:
            add("robinhood_chain_id", PASS, f"eth_chainId={chain_id}")
        else:
            add(
                "robinhood_chain_id",
                FAIL,
                f"eth_chainId={chain_id}, expected {RH_CHAIN_ID}",
            )
    except Exception as exc:
        add("robinhood_chain_id", UNKNOWN, f"rpc error: {type(exc).__name__}")

    # 2. Lighter endpoint profile + reachability ---------------------------
    try:
        profile_ok = (
            endpoint_profile is not None
            and endpoint_profile("testnet").chain_id == SIGNING_CHAIN_ID
            and bool(endpoint_profile("testnet").api_url)
        )
        resp = probe.get(api_v1 + "/orderBookDetails")
        body = resp.json()
        reachable = resp.status_code == 200 and (
            not isinstance(body, dict) or body.get("code", 200) == 200
        )
        if profile_ok and reachable:
            add("lighter_endpoint_profile", PASS, "profile pinned; api reachable (200)")
        elif not profile_ok:
            add("lighter_endpoint_profile", FAIL, "endpoint profile not verified")
        else:
            add(
                "lighter_endpoint_profile",
                FAIL,
                f"api unreachable (status={resp.status_code})",
            )
    except Exception as exc:
        add("lighter_endpoint_profile", UNKNOWN, f"probe error: {type(exc).__name__}")

    # 3. Signing-domain chain id -------------------------------------------
    try:
        if signing_domain_chain_id is not None:
            value = signing_domain_chain_id("testnet")
            if value == SIGNING_CHAIN_ID:
                add("signing_domain", PASS, f"chain_id={value}")
            else:
                add(
                    "signing_domain",
                    FAIL,
                    f"chain_id={value}, expected {SIGNING_CHAIN_ID}",
                )
        else:
            add("signing_domain", UNKNOWN, "endpoint_profile module unavailable")
    except Exception as exc:
        add("signing_domain", UNKNOWN, f"module error: {type(exc).__name__}")

    # 4. Owner wallet configured -------------------------------------------
    if owner and _ADDR_RE.fullmatch(str(owner)):
        add("owner_wallet", PASS, f"configured {mask_address(owner)}")
    elif owner:
        add("owner_wallet", FAIL, f"malformed address {mask_address(owner)}")
    else:
        add("owner_wallet", FAIL, "no owner address configured")

    # 5. Account index discovered ------------------------------------------
    if not owner:
        add("account_index", FAIL, "owner address required for discovery")
    else:
        try:
            resp = probe.get(
                api_v1 + "/accountsByL1Address", {"l1_address": owner}
            )
            body = resp.json()
            accounts = _find_first_list(
                body, ("sub_accounts", "accounts", "account_indices")
            )
            if resp.status_code == 200 and accounts:
                first = accounts[0]
                idx = None
                if isinstance(first, dict):
                    idx = first.get("index", first.get("account_index"))
                elif isinstance(first, int):
                    idx = first
                if idx is not None:
                    try:
                        account_index = int(idx)
                    except (TypeError, ValueError):
                        account_index = None
                add(
                    "account_index",
                    PASS,
                    f"{len(accounts)} sub-account(s) discovered",
                )
            else:
                add("account_index", FAIL, "no sub-account for owner address")
        except Exception as exc:
            add("account_index", UNKNOWN, f"probe error: {type(exc).__name__}")

    # 6. API-key slot selected ---------------------------------------------
    if cfg.api_key_index is not None:
        add("api_key_slot", PASS, f"api_key_index={cfg.api_key_index}")
    else:
        add("api_key_slot", FAIL, "no api_key_index configured")

    # 7. API key present in signer (canonical ``api_key_configured`` ONLY) --
    if not cfg.signer_base_url:
        add("signer_api_key", UNKNOWN, "signer base url not configured")
    else:
        try:
            resp = probe.get(cfg.signer_base_url + "/readiness")
            body = resp.json()
        except Exception as exc:
            add("signer_api_key", UNKNOWN, f"signer error: {type(exc).__name__}")
        else:
            if resp.status_code == 200 and isinstance(body, dict):
                if "api_key_configured" in body:
                    if _as_bool(body["api_key_configured"]) is True:
                        add("signer_api_key", PASS, "signer reports api key configured")
                    else:
                        add("signer_api_key", FAIL, "signer reports api key not configured")
                else:
                    add(
                        "signer_api_key",
                        FAIL,
                        "signer readiness missing canonical field api_key_configured",
                    )
            else:
                status = resp.status_code if isinstance(body, dict) else resp.status_code
                add("signer_api_key", FAIL, f"signer readiness returned {status}")

    # 8. API key registered on venue ---------------------------------------
    if account_index is None or cfg.api_key_index is None:
        add("api_key_registered", FAIL, "account_index / api_key_index unresolved")
    else:
        try:
            resp = probe.get(
                api_v1 + "/apikeys",
                {"account_index": account_index, "api_key_index": cfg.api_key_index},
            )
            body = resp.json()
            code = body.get("code") if isinstance(body, dict) else None
            keys = _find_first_list(body, ("api_keys", "apikeys", "keys"))
            if code == APIKEY_NOT_FOUND_CODE:
                add("api_key_registered", FAIL, "not registered (code 21109)")
            elif resp.status_code == 200 and (keys or code == 200):
                add("api_key_registered", PASS, "registered=true")
            else:
                add("api_key_registered", FAIL, "registration not confirmed")
        except Exception as exc:
            add("api_key_registered", UNKNOWN, f"probe error: {type(exc).__name__}")

    # 9. Gas balance present ------------------------------------------------
    if not owner:
        add("gas_balance", FAIL, "owner address required")
    else:
        try:
            raw = probe.rpc(RH_RPC_URL, "eth_getBalance", [owner, "latest"])
            wei = int(str(raw), 16) if isinstance(raw, str) else int(raw)
            if wei > 0:
                add("gas_balance", PASS, "balance > 0")
            else:
                add("gas_balance", FAIL, "zero gas balance")
        except Exception as exc:
            add("gas_balance", UNKNOWN, f"rpc error: {type(exc).__name__}")

    # 10. Collateral route verified ----------------------------------------
    try:
        constants_ok = bool(USDG_TOKEN) and bool(ZKLIGHTER_DEPOSIT)
        resp = probe.get(api_v1 + "/assetDetails")
        body = resp.json()
        asset_present = resp.status_code == 200 and (
            _contains_text(body, "USDG") or _contains_text(body, USDG_TOKEN)
        )
        if constants_ok and asset_present:
            add(
                "collateral_route",
                PASS,
                f"USDG {mask_address(USDG_TOKEN)} + deposit "
                f"{mask_address(ZKLIGHTER_DEPOSIT)} present",
            )
        elif not constants_ok:
            add("collateral_route", FAIL, "collateral constants missing")
        else:
            add("collateral_route", FAIL, "USDG asset absent from assetDetails")
    except Exception as exc:
        add("collateral_route", UNKNOWN, f"probe error: {type(exc).__name__}")

    # 11. Collateral balance present ---------------------------------------
    if account_index is None:
        add("collateral_balance", FAIL, "account_index unresolved")
    else:
        try:
            resp = probe.get(
                api_v1 + "/account", {"by": "index", "value": account_index}
            )
            body = resp.json()
            collateral = _to_float(
                _find_first_value(body, ("collateral", "available_balance", "balance"))
            )
            if resp.status_code == 200 and collateral is not None and collateral > 0:
                add("collateral_balance", PASS, "collateral > 0")
            elif resp.status_code == 200 and collateral is not None:
                add("collateral_balance", FAIL, "zero collateral balance")
            else:
                add("collateral_balance", FAIL, "collateral field not found")
        except Exception as exc:
            add("collateral_balance", UNKNOWN, f"probe error: {type(exc).__name__}")

    # 12. Signer healthy ----------------------------------------------------
    if not cfg.signer_base_url:
        add("signer_health", UNKNOWN, "signer base url not configured")
    else:
        try:
            resp = probe.get(cfg.signer_base_url + "/health")
            if resp.status_code == 200:
                add("signer_health", PASS, "signer /health 200")
            else:
                add("signer_health", FAIL, f"signer /health {resp.status_code}")
        except Exception as exc:
            add("signer_health", UNKNOWN, f"signer error: {type(exc).__name__}")

    # 13. Signer readiness --------------------------------------------------
    signer_submission: Optional[bool] = None
    if not cfg.signer_base_url:
        add("signer_readiness", UNKNOWN, "signer base url not configured")
    else:
        try:
            resp = probe.get(cfg.signer_base_url + "/readiness")
            body = resp.json()
            submission = _as_bool(_find_first_value(body, ("submission_enabled",)))
            facts = _as_bool(_find_first_value(body, ("venue_facts_verified",)))
            signer_submission = submission
            if resp.status_code == 200 and submission is True and facts is True:
                add(
                    "signer_readiness",
                    PASS,
                    "submission_enabled and venue_facts_verified",
                )
            elif resp.status_code == 200 and (submission is not None or facts is not None):
                add(
                    "signer_readiness",
                    FAIL,
                    f"submission_enabled={submission} venue_facts_verified={facts}",
                )
            else:
                add("signer_readiness", UNKNOWN, "signer readiness fields absent")
        except Exception as exc:
            add("signer_readiness", UNKNOWN, f"signer error: {type(exc).__name__}")

    # 14. Submission enabled ------------------------------------------------
    if cfg.submission_enabled is True or signer_submission is True:
        source = "settings" if cfg.submission_enabled is True else "signer"
        add("submission_enabled", PASS, f"enabled ({source})")
    elif cfg.submission_enabled is False:
        add("submission_enabled", FAIL, "submission disabled by settings flag")
    else:
        add("submission_enabled", FAIL, "submission flag not enabled")

    # 15. SDK distribution pinned to 1.1.2 ---------------------------------
    #     Signer-reported when a signer is configured; local importlib fallback
    #     otherwise (credential-free local run).
    if cfg.signer_base_url:
        try:
            resp = probe.get(cfg.signer_base_url + "/readiness")
            body = resp.json()
        except Exception as exc:
            add("sdk_version", UNKNOWN, f"signer error: {type(exc).__name__}")
        else:
            if resp.status_code == 200 and isinstance(body, dict):
                dist = body.get("sdk_distribution")
                ver = body.get("sdk_version")
                if dist is None or ver is None:
                    add("sdk_version", FAIL, "signer did not report sdk distribution")
                elif dist == LIGHTER_SDK_DISTRIBUTION and ver == LIGHTER_SDK_VERSION:
                    add("sdk_version", PASS, f"signer {dist}=={ver}")
                else:
                    add(
                        "sdk_version",
                        FAIL,
                        f"signer sdk {dist}=={ver}, expected "
                        f"{LIGHTER_SDK_DISTRIBUTION}=={LIGHTER_SDK_VERSION}",
                    )
            else:
                add("sdk_version", FAIL, f"signer readiness returned {resp.status_code}")
    else:
        sdk_ver = _installed_sdk_version()
        if sdk_ver is None:
            add("sdk_version", UNKNOWN, "lighter-sdk not importable in this env")
        elif sdk_ver == LIGHTER_SDK_VERSION:
            add("sdk_version", PASS, f"lighter-sdk=={sdk_ver}")
        else:
            add("sdk_version", FAIL, f"lighter-sdk=={sdk_ver}, expected {LIGHTER_SDK_VERSION}")

    # 16. Official ROBINHOOD_TESTNET profile equality ----------------------
    try:
        if endpoint_profile is None:
            add("robinhood_testnet_profile", UNKNOWN, "endpoint_profile module unavailable")
        else:
            prof = endpoint_profile("testnet")
            if prof.name == ROBINHOOD_TESTNET_PROFILE_NAME and prof.chain_id == SIGNING_CHAIN_ID:
                add("robinhood_testnet_profile", PASS, f"name={prof.name} chain_id={prof.chain_id}")
            else:
                add("robinhood_testnet_profile", FAIL, f"name={prof.name} chain_id={prof.chain_id}")
    except Exception as exc:
        add("robinhood_testnet_profile", UNKNOWN, f"module error: {type(exc).__name__}")

    # 17. Native signer library loaded + hash verified (canonical fields) ---
    if not cfg.signer_base_url:
        add("native_signer", UNKNOWN, "signer base url not configured")
    else:
        try:
            resp = probe.get(cfg.signer_base_url + "/readiness")
            body = resp.json()
        except Exception as exc:
            add("native_signer", UNKNOWN, f"signer error: {type(exc).__name__}")
        else:
            if resp.status_code == 200 and isinstance(body, dict):
                if "native_signer_loaded" not in body or "native_signer_sha256" not in body:
                    add(
                        "native_signer",
                        FAIL,
                        "signer readiness missing canonical native-signer field(s)",
                    )
                else:
                    loaded = _as_bool(body["native_signer_loaded"])
                    raw_digest = body["native_signer_sha256"]
                    digest = (
                        str(raw_digest).lower().replace("0x", "")
                        if raw_digest is not None
                        else None
                    )
                    if loaded is not True:
                        add("native_signer", FAIL, "native signer not loaded")
                    elif digest in NATIVE_SIGNER_SHA256:
                        add("native_signer", PASS, "native signer loaded; sha256 verified")
                    else:
                        add("native_signer", FAIL, "native signer sha256 mismatch")
            else:
                add("native_signer", FAIL, f"signer readiness returned {resp.status_code}")

    # 18. Signer has no public domain / TCP proxy --------------------------
    if not cfg.signer_base_url:
        add("signer_no_public_domain", UNKNOWN, "signer base url not configured")
    else:
        host = _host_of(cfg.signer_base_url)
        private = _is_private_host(host)
        exposed: Optional[bool]
        try:
            resp = probe.get(cfg.signer_base_url + "/readiness")
            exposed = _as_bool(
                _find_first_value(
                    resp.json(),
                    ("has_public_domain", "public_domain", "tcp_proxy", "publicly_exposed"),
                )
            )
        except Exception:
            exposed = None
        if not private:
            add("signer_no_public_domain", FAIL, f"signer host {host or '<none>'} is not private/internal")
        elif exposed is True:
            add("signer_no_public_domain", FAIL, "signer reports a public domain / TCP proxy")
        else:
            add("signer_no_public_domain", PASS, f"private host {host}; no public domain")

    # 19. API service health -----------------------------------------------
    if not cfg.api_base_url:
        add("api_health", UNKNOWN, "api base url not configured")
    else:
        try:
            resp = probe.get(cfg.api_base_url + "/health")
            body = resp.json()
            healthy = resp.status_code == 200 and (
                not isinstance(body, dict)
                or str(body.get("status", "ok")).lower() in ("ok", "healthy", "up")
            )
            if healthy:
                add("api_health", PASS, "api /health 200")
            else:
                add("api_health", FAIL, f"api /health {resp.status_code}")
        except Exception as exc:
            add("api_health", UNKNOWN, f"api error: {type(exc).__name__}")

    # 20. Worker health (fresh heartbeat) ----------------------------------
    worker_status_ok = False
    worker_source_sha: Optional[str] = None
    worker_url = cfg.worker_health_url or (
        cfg.api_base_url + "/health/worker" if cfg.api_base_url else None
    )
    if not worker_url:
        add("worker_health", UNKNOWN, "worker health url not configured")
    else:
        try:
            resp = probe.get(worker_url)
            body = resp.json()
        except Exception as exc:
            add("worker_health", UNKNOWN, f"worker error: {type(exc).__name__}")
        else:
            status = body.get("status") if isinstance(body, dict) else None
            if resp.status_code == 200 and status == "ok":
                worker_status_ok = True
                if isinstance(body, dict):
                    worker_source_sha = body.get("source_git_sha")
                age = _to_float(body.get("heartbeat_age_seconds")) if isinstance(body, dict) else None
                if age is not None and age <= WORKER_HEARTBEAT_MAX_AGE_S:
                    add("worker_health", PASS, f"fresh heartbeat (age={age:g}s)")
                else:
                    add("worker_health", FAIL, f"stale heartbeat (age={age})")
            elif resp.status_code == 503 and isinstance(body, dict) and status:
                add("worker_health", FAIL, f"worker {status}")
            else:
                add("worker_health", FAIL, f"worker health {resp.status_code}")

    # 21. Owner USDG balance (read-only on-chain eth_call) -----------------
    if not owner:
        add("owner_usdg_balance", FAIL, "owner address required")
    else:
        try:
            bal = _eth_call_uint(probe, USDG_TOKEN, _ERC20_BALANCE_OF + _pad_address(owner))
            if bal is None:
                add("owner_usdg_balance", FAIL, "USDG balanceOf returned no data")
            elif bal > 0:
                add("owner_usdg_balance", PASS, "USDG balance > 0")
            else:
                add("owner_usdg_balance", FAIL, "zero USDG balance")
        except Exception as exc:
            add("owner_usdg_balance", UNKNOWN, f"rpc error: {type(exc).__name__}")

    # 22. USDG allowance to the deposit contract ---------------------------
    if not owner:
        add("usdg_allowance", FAIL, "owner address required")
    else:
        try:
            data = _ERC20_ALLOWANCE + _pad_address(owner) + _pad_address(ZKLIGHTER_DEPOSIT)
            allow = _eth_call_uint(probe, USDG_TOKEN, data)
            if allow is None:
                add("usdg_allowance", FAIL, "allowance returned no data")
            elif allow > 0:
                add("usdg_allowance", PASS, f"allowance to {mask_address(ZKLIGHTER_DEPOSIT)} > 0")
            else:
                add("usdg_allowance", FAIL, "zero allowance to deposit contract")
        except Exception as exc:
            add("usdg_allowance", UNKNOWN, f"rpc error: {type(exc).__name__}")

    # 23. No UNKNOWN-venue execution command -------------------------------
    if not cfg.api_base_url:
        add("no_unknown_execution_command", UNKNOWN, "api base url not configured")
    else:
        sc, ebody, err = _execution()
        count = (
            _to_int(ebody.get("unknown_venue_order_count"))
            if sc == 200 and isinstance(ebody, dict)
            else None
        )
        if err is not None:
            add("no_unknown_execution_command", UNKNOWN, f"api error: {type(err).__name__}")
        elif count == 0:
            add("no_unknown_execution_command", PASS, "no unknown-venue order")
        elif count is not None and count > 0:
            add("no_unknown_execution_command", FAIL, f"{count} unknown-venue order(s)")
        else:
            add("no_unknown_execution_command", FAIL, "execution safety counts unavailable")

    # 24. Global active no-paper scan / attestation ------------------------
    checks.append(_no_paper_check())

    # 25. Emergency halt state ---------------------------------------------
    if not cfg.api_base_url:
        add("emergency_halt", UNKNOWN, "api base url not configured")
    else:
        sc, ebody, err = _execution()
        halt = (
            _to_int(ebody.get("active_halt_count"))
            if sc == 200 and isinstance(ebody, dict)
            else None
        )
        if err is not None or sc != 200 or halt is None:
            add("emergency_halt", FAIL, "execution safety counts unavailable")
        elif halt == 0:
            add("emergency_halt", PASS, "no active halt")
        else:
            add("emergency_halt", FAIL, f"active emergency halt ({halt})")

    # 26. No unreconciled submitted order ----------------------------------
    if not cfg.api_base_url:
        add("no_unreconciled_submitted_order", UNKNOWN, "api base url not configured")
    else:
        sc, ebody, err = _execution()
        count = (
            _to_int(ebody.get("submitted_unreconciled_count"))
            if sc == 200 and isinstance(ebody, dict)
            else None
        )
        if err is not None or sc != 200 or count is None:
            add("no_unreconciled_submitted_order", FAIL, "execution safety counts unavailable")
        elif count == 0:
            add("no_unreconciled_submitted_order", PASS, "no unreconciled submitted order")
        else:
            add("no_unreconciled_submitted_order", FAIL, f"{count} unreconciled submitted order(s)")

    # 27. No pending registration command ----------------------------------
    if not cfg.api_base_url:
        add("no_pending_registration_command", UNKNOWN, "api base url not configured")
    else:
        sc, ebody, err = _execution()
        count = (
            _to_int(ebody.get("pending_registration_count"))
            if sc == 200 and isinstance(ebody, dict)
            else None
        )
        if err is not None or sc != 200 or count is None:
            add("no_pending_registration_command", FAIL, "execution safety counts unavailable")
        elif count == 0:
            add("no_pending_registration_command", PASS, "no pending registration command")
        else:
            add("no_pending_registration_command", FAIL, f"{count} pending registration command(s)")

    # 28. Build provenance verified across api / worker / signer -----------
    if not cfg.api_base_url or not cfg.signer_base_url:
        add("build_provenance", UNKNOWN, "api/signer base url not configured")
    else:
        checks.append(
            _build_provenance_check(probe, cfg, worker_status_ok, worker_source_sha)
        )

    ok = all(c.status == PASS for c in checks)
    return ok, checks


def _build_provenance_check(
    probe: Probe,
    cfg: ReadinessConfig,
    worker_status_ok: bool,
    worker_source_sha: Optional[str],
) -> Check:
    """Verify a single ``source_git_sha`` provenance across all three surfaces."""
    name = "build_provenance"
    # --- API /health/build ---
    try:
        resp = probe.get(cfg.api_base_url + "/health/build")
        abody = resp.json()
    except Exception as exc:  # noqa: BLE001
        return Check(name, FAIL, f"api build unavailable: {type(exc).__name__}")
    api_build = abody.get("build") if isinstance(abody, dict) else None
    api_tree_match = abody.get("tree_match") if isinstance(abody, dict) else None
    api_sha = api_build.get("source_git_sha") if isinstance(api_build, dict) else None
    if not api_build or not _is_sha40(api_sha):
        return Check(name, FAIL, "api build provenance missing/placeholder")
    if api_tree_match is not True:
        return Check(name, FAIL, "api runtime tree does not match attested build")

    # --- signer /readiness ---
    try:
        resp = probe.get(cfg.signer_base_url + "/readiness")
        sbody = resp.json()
    except Exception as exc:  # noqa: BLE001
        return Check(name, FAIL, f"signer build unavailable: {type(exc).__name__}")
    signer_build = sbody.get("build") if isinstance(sbody, dict) else None
    signer_tree_match = sbody.get("build_tree_match") if isinstance(sbody, dict) else None
    signer_sha = signer_build.get("source_git_sha") if isinstance(signer_build, dict) else None
    if not signer_build or not _is_sha40(signer_sha):
        return Check(name, FAIL, "signer build provenance missing/placeholder")
    if signer_tree_match is not True:
        return Check(name, FAIL, "signer runtime tree does not match attested build")
    if signer_sha.lower() != api_sha.lower():
        return Check(name, FAIL, "signer/api source_git_sha mismatch")

    # --- worker /health/worker (already probed in check #20) ---
    if not worker_status_ok:
        return Check(name, FAIL, "worker provenance unavailable")
    if not _is_sha40(worker_source_sha) or str(worker_source_sha).lower() != api_sha.lower():
        return Check(name, FAIL, "worker/api source_git_sha mismatch")

    return Check(name, PASS, f"sha {api_sha[:8]} verified across api/worker/signer")


# ---------------------------------------------------------------------------
# Rendering + exit code.
# ---------------------------------------------------------------------------
def exit_code(ok: bool) -> int:
    return 0 if ok else 1


def print_report(checks: list[Check], stream: Any = None) -> int:
    """Print a sanitized report and return the process exit code."""

    out = stream if stream is not None else sys.stdout
    ok = all(c.status == PASS for c in checks)
    for check in checks:
        line = f"[{check.status:>7}] {check.name}: {check.reason}"
        print(scrub(line), file=out)
    result = "READY" if ok else "NOT-READY"
    print(scrub(f"RESULT: {result}"), file=out)
    return exit_code(ok)


# ---------------------------------------------------------------------------
# Real (network) probe + entrypoint.
# ---------------------------------------------------------------------------
class HttpProbe:
    """Read-only httpx-backed transport against public testnet endpoints."""

    def __init__(self, timeout: float = 10.0) -> None:
        import httpx

        self._httpx = httpx
        self._timeout = timeout

    def get(self, url: str, params: Optional[dict[str, Any]] = None) -> ProbeResponse:
        resp = self._httpx.get(url, params=params, timeout=self._timeout)
        try:
            body = resp.json()
        except Exception:
            body = None
        return ProbeResponse(status_code=resp.status_code, body=body)

    def rpc(self, url: str, method: str, params: list[Any]) -> Any:
        payload = {"jsonrpc": "2.0", "id": 1, "method": method, "params": params}
        resp = self._httpx.post(url, json=payload, timeout=self._timeout)
        data = resp.json()
        if isinstance(data, dict) and "result" in data:
            return data["result"]
        raise RuntimeError("jsonrpc response missing result")


class _OfflineProbe:
    """A probe that refuses all I/O (every network check degrades to UNKNOWN).

    Selected via ``PURP_READINESS_NO_NETWORK`` so the CLI can be exercised end
    to end -- exit code, sanitized report, no traceback -- without any network
    access (used by the shim subprocess test).
    """

    def get(self, url: str, params: Optional[dict[str, Any]] = None) -> ProbeResponse:
        raise RuntimeError("network disabled")

    def rpc(self, url: str, method: str, params: list[Any]) -> Any:
        raise RuntimeError("network disabled")


def _make_probe() -> Probe:
    if os.environ.get("PURP_READINESS_NO_NETWORK"):
        return _OfflineProbe()
    return HttpProbe()


def main(argv: Optional[list[str]] = None) -> int:
    _ = argv  # No options today; kept for a stable CLI signature.
    try:
        probe: Probe = _make_probe()
    except Exception as exc:  # httpx missing, etc.
        print(scrub(f"[{UNKNOWN:>7}] probe_init: {type(exc).__name__}"))
        print("RESULT: NOT-READY")
        return 1
    _ok, checks = run_readiness(probe)
    return print_report(checks)


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
