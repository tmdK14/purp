"""Read-only Plan 6A live-testnet credential / venue readiness probe.

Prints one SANITIZED readiness line per prerequisite check (``PASS`` / ``FAIL``
/ ``UNKNOWN`` plus a short reason) followed by a final
``RESULT: READY|NOT-READY`` line. The process exits ``0`` only when *every*
prerequisite passes; any ``FAIL`` or ``UNKNOWN`` yields a nonzero exit.

Design notes
------------
* This module never mutates anything. The real probe performs only read-only
  HTTP/JSON-RPC requests against public Robinhood-Chain testnet endpoints.
* All venue/HTTP access is funnelled through an injected ``probe`` object
  (:class:`HttpProbe` in production, a fake in tests) so the logic in
  :func:`run_readiness` can be exercised with canned responses and never
  touches the network under test.
* Settings are read defensively via ``getattr(settings, name, default)`` and a
  small set of environment-variable fallbacks. This module deliberately does
  **not** import any not-yet-added config attribute directly, and it never
  reads or prints a private key, signature, or secret token.
* Every check degrades gracefully: a probe exception is caught and rendered as
  ``UNKNOWN`` rather than propagating.

Verified facts (docs/live-trading/plan6a-phase3-verified-facts.md):
    RH testnet EVM chain id 46630 (eth_chainId @ rpc.testnet.chain.robinhood.com)
    Lighter RH-testnet API https://api.rh-testnet.lighter.xyz/api/v1
    Signing-domain chain id 300 (ROBINHOOD_TESTNET endpoint profile)
    USDG collateral token 0x581f62c0901d4dce2553cb6140dBb4CeE533d834 (6dp)
    ZkLighter deposit 0x8413Cd5B9856B6D156A8A1066D778885FeaE38F8
    Faucet 0xE831a22E1b09D2F25dae664BAe2EA45F8e257dd0
"""
from __future__ import annotations

import os
import re
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterable, Optional, Protocol

# ---------------------------------------------------------------------------
# Make ``app`` importable when run as a plain script from the repo root.
# ---------------------------------------------------------------------------
_API_ROOT = Path(__file__).resolve().parents[1] / "apps" / "api"
if _API_ROOT.is_dir() and str(_API_ROOT) not in sys.path:
    sys.path.insert(0, str(_API_ROOT))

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

PASS = "PASS"
FAIL = "FAIL"
UNKNOWN = "UNKNOWN"


def lighter_api_v1() -> str:
    base = _FALLBACK_LIGHTER_API
    if endpoint_profile is not None:
        try:
            base = endpoint_profile("testnet").api_url
        except Exception:
            base = _FALLBACK_LIGHTER_API
    return base.rstrip("/") + "/api/v1"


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
    "PURP_SIGNER_BASE_URL",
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

    return ReadinessConfig(
        owner_address=owner,
        api_key_index=api_key_index,
        signer_base_url=signer.rstrip("/") if signer else None,
        submission_enabled=_as_bool(submit_raw),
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
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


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

    # 7. API key present in signer -----------------------------------------
    if not cfg.signer_base_url:
        add("signer_api_key", UNKNOWN, "signer base url not configured")
    else:
        try:
            resp = probe.get(cfg.signer_base_url + "/readiness")
            body = resp.json()
            present = _find_first_value(
                body,
                ("api_key_present", "credential_present", "key_loaded", "api_key_loaded"),
            )
            if resp.status_code == 200 and _as_bool(present) is True:
                add("signer_api_key", PASS, "signer reports api key loaded")
            elif resp.status_code == 200 and present is not None:
                add("signer_api_key", FAIL, "signer reports api key not loaded")
            else:
                add("signer_api_key", UNKNOWN, "signer readiness lacks key field")
        except Exception as exc:
            add("signer_api_key", UNKNOWN, f"signer error: {type(exc).__name__}")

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

    # 15. Emergency halt state ---------------------------------------------
    checks.append(_halt_state_check())

    ok = all(c.status == PASS for c in checks)
    return ok, checks


def _halt_state_check() -> Check:
    """Report the emergency-halt state if a DB-free getter exists.

    ``app.trading.halt.triggers`` only exposes a static trigger/profile
    taxonomy; the live halt state lives behind the database. There is no
    trivially importable, DB-independent read-only getter, so this reports
    ``UNKNOWN`` with that reason rather than opening a database connection.
    """

    import importlib

    for module_name, getters in (
        ("app.trading.halt.state", ("current_halt_state", "get_halt_state", "is_halted")),
        ("app.trading.halt", ("current_halt_state", "get_halt_state", "is_halted")),
    ):
        try:
            module = importlib.import_module(module_name)
        except Exception:
            continue
        for getter in getters:
            fn = getattr(module, getter, None)
            if callable(fn):
                try:
                    state = fn()
                except Exception:
                    return Check(
                        "emergency_halt",
                        UNKNOWN,
                        f"{module_name}.{getter} requires runtime context",
                    )
                if isinstance(state, dict):
                    halted = bool(state.get("halted"))
                else:
                    halted = bool(state)
                if halted:
                    return Check("emergency_halt", FAIL, "system is halted")
                return Check("emergency_halt", PASS, "no active halt")
    return Check(
        "emergency_halt",
        UNKNOWN,
        "no DB-free halt-state getter in app.trading.halt",
    )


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


def main(argv: Optional[list[str]] = None) -> int:
    _ = argv  # No options today; kept for a stable CLI signature.
    try:
        probe: Probe = HttpProbe()
    except Exception as exc:  # httpx missing, etc.
        print(scrub(f"[{UNKNOWN:>7}] probe_init: {type(exc).__name__}"))
        print("RESULT: NOT-READY")
        return 1
    _ok, checks = run_readiness(probe)
    return print_report(checks)


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
