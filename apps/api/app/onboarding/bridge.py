"""Read-only transport seam for the Lighter CCTP deposit bridge (Plan 6A).

The Robinhood/Lighter *testnet* funding path is **not** a direct on-chain
``approve``/``deposit`` against a ZkLighter contract. It is a Circle **CCTP**
flow exposed by the bridge control-plane at
``https://api.rh-testnet.lighter.xyz``:

* ``GET  /api/v1/deposit/networks``       — the supported *source* chains
  (verified to be **mainnet** chain ids: Arbitrum One ``42161``, Base ``8453``,
  Avalanche C-Chain ``43114``).
* ``POST /api/v1/createIntentAddress``     — mints a per-deposit intent address
  the operator would send USDC to. **This module NEVER performs this POST.** The
  payload is only ever *described* (see :func:`intent_address_payload`), never
  transmitted.
* ``GET  /api/v1/deposit/latest``          — reconciliation of pending/latest
  deposits for an L1 owner address (``code 29404`` when none exist).

This module is a *seam*: it defines read-only ports (callables) that the
planning layer depends on, plus a default :class:`HttpBridge` httpx
implementation for runtime. **Tests inject fakes** so the network is never
touched and ``createIntentAddress`` is never called.

Nothing here submits a transaction, builds signed calldata, or claims any asset
is held. The only outbound calls the default implementation makes are ``GET``
requests with a short timeout; there is **no ``POST`` code path anywhere**.
"""
from __future__ import annotations

from typing import Any, Callable, Optional, Protocol

# --------------------------------------------------------------------------- #
# Verified endpoint facts (Plan 6A). Never widened here.
# --------------------------------------------------------------------------- #
#: Base URL of the Robinhood/Lighter testnet bridge control-plane.
BRIDGE_API_BASE = "https://api.rh-testnet.lighter.xyz"
#: Supported *source* chains for a CCTP deposit (mainnet chain ids/names).
DEPOSIT_NETWORKS_PATH = "/api/v1/deposit/networks"
#: Mints a per-deposit intent address. NEVER POSTed by this module.
CREATE_INTENT_PATH = "/api/v1/createIntentAddress"
#: Reconciliation of pending/latest deposits for an L1 owner address.
DEPOSIT_LATEST_PATH = "/api/v1/deposit/latest"
#: The only source token the bridge accepts on the CCTP path.
SOURCE_TOKEN = "USDC"

#: Bridge sentinel returned by ``deposit/latest`` when no deposit exists.
DEPOSIT_LATEST_NONE_CODE = 29404
#: Short read timeout (seconds) for the default runtime transport.
DEFAULT_TIMEOUT_SECONDS = 5.0


# --------------------------------------------------------------------------- #
# Read-only transport ports (callables). Tests inject fakes.
# --------------------------------------------------------------------------- #
class BridgeNetworksPort(Protocol):
    """Return the parsed ``deposit/networks`` list: ``[{"name","chain_id"}]``."""

    def __call__(self) -> list[dict[str, Any]]:  # pragma: no cover - protocol
        ...


class BridgeDepositStatePort(Protocol):
    """Return the ``deposit/latest`` state for an L1 owner address.

    Implementations return the parsed bridge JSON (which uses ``code 29404`` to
    mean "no deposit"); callers should collapse it with
    :func:`classify_deposit_state`.
    """

    def __call__(self, l1_address: str) -> dict[str, Any]:  # pragma: no cover
        ...


def classify_deposit_state(raw: Optional[dict[str, Any]]) -> str:
    """Collapse a raw ``deposit/latest`` payload to a coarse, sanitized state.

    Never echoes an address or raw amount: returns one of ``"none"`` (the
    ``29404`` sentinel or an empty result), ``"pending"``, or ``"reported"``.
    """
    if not raw:
        return "none"
    code = raw.get("code")
    if code == DEPOSIT_LATEST_NONE_CODE:
        return "none"
    # Common shapes: {"pending": [...]} / {"latest": {...}} / {"deposits": [...]}.
    if raw.get("pending"):
        return "pending"
    if raw.get("latest") or raw.get("deposits"):
        return "reported"
    return "reported"


def intent_address_payload(
    *, chain_id: Any, from_addr: Optional[str], amount: str
) -> dict[str, Any]:
    """Build (but NEVER send) the ``createIntentAddress`` form payload.

    This is purely descriptive: it documents the request the operator *would*
    make. It is never transmitted by this module. ``from_addr`` is passed
    through verbatim by design so the planning layer can mask it before it ever
    reaches a sanitized plan; the runtime transport never calls this to POST.
    """
    return {
        "endpoint": CREATE_INTENT_PATH,
        "chain_id": chain_id,
        "from_addr": from_addr,
        "amount": amount,
    }


# --------------------------------------------------------------------------- #
# Default runtime transport (httpx, GET-only, short timeout).
# --------------------------------------------------------------------------- #
class HttpBridge:
    """Default runtime transport for the bridge control-plane (GET-only).

    Only two read endpoints are ever hit: ``deposit/networks`` and
    ``deposit/latest``. There is deliberately **no** ``createIntentAddress``
    call path here — a real deposit is forbidden under the testnet-only /
    no-real-funds mandate, and CCTP source chains are mainnet. Tests never use
    this class; they inject fake ports instead.
    """

    def __init__(
        self,
        *,
        base_url: str = BRIDGE_API_BASE,
        timeout: float = DEFAULT_TIMEOUT_SECONDS,
    ) -> None:
        self._base_url = base_url.rstrip("/")
        self._timeout = timeout

    def _get_json(self, path: str, params: Optional[dict[str, Any]] = None) -> dict[str, Any]:
        # Imported lazily so importing this module (and the planning layer, and
        # the tests) never requires httpx to be importable at module load.
        import httpx

        url = f"{self._base_url}{path}"
        with httpx.Client(timeout=self._timeout) as client:
            response = client.get(url, params=params)
            response.raise_for_status()
            return response.json()

    def networks(self) -> list[dict[str, Any]]:
        """GET ``deposit/networks`` -> ``[{"name","chain_id"}, ...]``."""
        payload = self._get_json(DEPOSIT_NETWORKS_PATH)
        raw = payload.get("networks", []) if isinstance(payload, dict) else []
        return [
            {"name": entry.get("name"), "chain_id": str(entry.get("chain_id"))}
            for entry in raw
            if isinstance(entry, dict)
        ]

    def deposit_state(self, l1_address: str) -> dict[str, Any]:
        """GET ``deposit/latest?l1_address=<owner>`` -> raw bridge JSON."""
        return self._get_json(
            DEPOSIT_LATEST_PATH, params={"l1_address": l1_address}
        )


# Convenience default-port factories (still lazy: no network at import time).
def default_networks_port() -> BridgeNetworksPort:
    """A default networks port backed by :class:`HttpBridge` (runtime only)."""
    return HttpBridge().networks


def default_deposit_state_port() -> BridgeDepositStatePort:
    """A default deposit-state port backed by :class:`HttpBridge` (runtime)."""
    return HttpBridge().deposit_state


__all__ = [
    "BRIDGE_API_BASE",
    "DEPOSIT_NETWORKS_PATH",
    "CREATE_INTENT_PATH",
    "DEPOSIT_LATEST_PATH",
    "SOURCE_TOKEN",
    "DEPOSIT_LATEST_NONE_CODE",
    "BridgeNetworksPort",
    "BridgeDepositStatePort",
    "classify_deposit_state",
    "intent_address_payload",
    "HttpBridge",
    "default_networks_port",
    "default_deposit_state_port",
]
