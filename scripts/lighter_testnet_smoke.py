"""Manual, read-only Robinhood Chain Lighter testnet smoke test (Plan 2).

Run this by hand against ``https://api.rh-testnet.lighter.xyz`` to confirm the
Plan 2 read stack (config -> client -> read gateway -> reconciliation diff)
talks to the live testnet exactly as the fixtures model it. It is NOT part of
normal CI: it refuses to do anything unless the operator explicitly opts in via
environment variables, and it SKIPS SAFELY (exit 0) when they are absent.

Boundary (hard requirement): every venue interaction here is an authenticated
or public GET. This script never mints an API key, never binds a signing key,
never signs an order, never transmits a transaction, never revokes or withdraws
an order, and never mutates any venue state. It reuses only the read-only Plan 2
components and prints a SANITIZED report (no raw addresses, keys, or tokens).

Usage::

    PURP_LIGHTER_SMOKE=1 \
    PURP_LIGHTER_SMOKE_ACCOUNT_INDEX=<int> \
    [PURP_LIGHTER_SMOKE_READ_TOKEN=<bearer>] \
    python scripts/lighter_testnet_smoke.py

Exit code is 0 on success (including every safe-skip path) and non-zero only if
a reachable PUBLIC read failed (network or parse). Skipped authenticated reads
never fail the run.
"""
from __future__ import annotations

import asyncio
import os
import sys
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path

# Make the ``app`` package importable when run as a standalone script.
_ROOT = Path(__file__).resolve().parents[1]
_API_ROOT = _ROOT / "apps" / "api"
if str(_API_ROOT) not in sys.path:
    sys.path.insert(0, str(_API_ROOT))

import httpx  # noqa: E402

from app.trading.reconciliation import diff as recon  # noqa: E402
from app.venues.lighter.client import LighterReadClient  # noqa: E402
from app.venues.lighter.config import lighter_base_url  # noqa: E402
from app.venues.lighter.read_gateway import LighterReadGateway  # noqa: E402

# Public nextNonce probe uses the conventional read api-key slot; no signing.
_READ_API_KEY_INDEX = 2
_STALE_LIMIT_SECONDS = 30.0

_PASS = "PASS"
_FAIL = "FAIL"
_SKIP = "SKIP"

_AUTH_SKIP_REASON = "auth required — obtained only behind the Plan 3 signer"


def _truthy(value: str | None) -> bool:
    return (value or "").strip().lower() in {"1", "true"}


class SmokeReadAuth:
    """Read-auth port for the smoke test.

    Returns the operator-supplied bearer token when present, otherwise an empty
    string. An empty token makes the client omit the Authorization header, which
    is exactly what the PUBLIC testnet reads need. It never signs, never reads a
    private key, and never derives a token cryptographically.
    """

    def __init__(self, token: str | None) -> None:
        self._token = token or ""

    def read_token(self, *, account_index: int, api_key_index: int) -> str:
        return self._token


@dataclass
class StepResult:
    name: str
    status: str
    detail: str
    public: bool = True


def _redact_addr(_: object) -> str:
    """Never echo a raw address; collapse to a fixed prefix only."""
    return "0x…"


def _emit(result: StepResult, results: list[StepResult]) -> None:
    results.append(result)
    print(f"  [{result.status}] {result.name}: {result.detail}")


async def _run_checks(
    gateway: LighterReadGateway,
    client: LighterReadClient,
    *,
    account_index: int,
    has_token: bool,
) -> list[StepResult]:
    results: list[StepResult] = []
    venue_positions: dict[int, Decimal] = {}
    venue_open_orders: set[int] = set()

    # a. systemConfig reachable (public GET, code 200).
    try:
        await client.get("systemConfig")
        _emit(StepResult("systemConfig reachable", _PASS, "code 200"), results)
    except Exception as exc:  # noqa: BLE001 - never raise out of a step
        _emit(StepResult("systemConfig reachable", _FAIL, repr(exc)), results)

    # b. market metadata (public).
    try:
        markets = await gateway.get_market_snapshot()
        _emit(
            StepResult("market metadata", _PASS, f"{len(markets)} markets"),
            results,
        )
    except Exception as exc:  # noqa: BLE001
        _emit(StepResult("market metadata", _FAIL, repr(exc)), results)

    # c. nextNonce for the account (public).
    try:
        body = await client.get(
            "nextNonce",
            params={
                "account_index": account_index,
                "api_key_index": _READ_API_KEY_INDEX,
            },
        )
        nonce = body.get("nonce")
        _emit(StepResult("nextNonce (public)", _PASS, f"nonce present={nonce is not None}"), results)
    except Exception as exc:  # noqa: BLE001
        _emit(StepResult("nextNonce (public)", _FAIL, repr(exc)), results)

    # d. account snapshot (public on testnet; empty token => no auth header).
    snapshot = None
    try:
        snapshot = await gateway.get_account_snapshot(account_index=account_index)
        venue_positions = {
            p.market_id: p.signed_size for p in snapshot.positions
        }
        _emit(
            StepResult(
                "account snapshot",
                _PASS,
                f"collateral={snapshot.balance.collateral} decimals; "
                f"positions={len(snapshot.positions)}",
            ),
            results,
        )
    except Exception as exc:  # noqa: BLE001
        _emit(StepResult("account snapshot", _FAIL, repr(exc)), results)

    # e. active orders (authenticated).
    if not has_token:
        _emit(
            StepResult("active orders (auth)", _SKIP, _AUTH_SKIP_REASON, public=False),
            results,
        )
    else:
        try:
            body = await client.get(
                "accountActiveOrders",
                params={"by": "index", "value": account_index},
                auth_token=gateway_read_token(gateway, account_index),
            )
            rows = body.get("orders", [])
            for row in rows:
                coid = row.get("client_order_index")
                if isinstance(coid, int):
                    venue_open_orders.add(coid)
            _emit(
                StepResult("active orders (auth)", _PASS, f"{len(rows)} open", public=False),
                results,
            )
        except Exception as exc:  # noqa: BLE001
            _emit(
                StepResult("active orders (auth)", _FAIL, repr(exc), public=False),
                results,
            )

    # f. inactive orders (authenticated).
    if not has_token:
        _emit(
            StepResult("inactive orders (auth)", _SKIP, _AUTH_SKIP_REASON, public=False),
            results,
        )
    else:
        try:
            body = await client.get(
                "accountInactiveOrders",
                params={"by": "index", "value": account_index},
                auth_token=gateway_read_token(gateway, account_index),
            )
            _emit(
                StepResult(
                    "inactive orders (auth)",
                    _PASS,
                    f"{len(body.get('orders', []))} historical",
                    public=False,
                ),
                results,
            )
        except Exception as exc:  # noqa: BLE001
            _emit(
                StepResult("inactive orders (auth)", _FAIL, repr(exc), public=False),
                results,
            )

    # g. trades / fills (authenticated).
    if not has_token:
        _emit(
            StepResult("trades/fills (auth)", _SKIP, _AUTH_SKIP_REASON, public=False),
            results,
        )
    else:
        try:
            fills = await gateway.list_recent_fills(account_index=account_index)
            _emit(
                StepResult("trades/fills (auth)", _PASS, f"{len(fills)} recent", public=False),
                results,
            )
        except Exception as exc:  # noqa: BLE001
            _emit(
                StepResult("trades/fills (auth)", _FAIL, repr(exc), public=False),
                results,
            )

    # h. positions + balances (derived from the snapshot already read).
    if snapshot is not None:
        _emit(
            StepResult(
                "positions + balances",
                _PASS,
                f"available={snapshot.balance.available_balance} decimals; "
                f"total_value={snapshot.balance.total_asset_value} decimals; "
                f"positions={len(snapshot.positions)}",
            ),
            results,
        )
    else:
        _emit(
            StepResult(
                "positions + balances",
                _SKIP,
                "account snapshot unavailable",
            ),
            results,
        )

    # i. reconciliation preview (READ-ONLY: no DB, no venue writes).
    # Diff venue state against an EMPTY local view to exercise the diff path.
    try:
        result = recon.combine(
            recon.diff_positions({}, venue_positions),
            recon.diff_open_orders(set(), venue_open_orders),
            recon.stale_data_incident(0.0, _STALE_LIMIT_SECONDS),
        )
        reasons = sorted({i.reason for i in result.incidents})
        _emit(
            StepResult(
                "reconciliation preview",
                _PASS,
                f"exposure_change_allowed={result.exposure_change_allowed}; "
                f"incident_reasons={reasons or 'none'}",
            ),
            results,
        )
    except Exception as exc:  # noqa: BLE001
        _emit(StepResult("reconciliation preview", _FAIL, repr(exc)), results)

    return results


def gateway_read_token(gateway: LighterReadGateway, account_index: int) -> str:
    """Return the operator token via the gateway's read-auth port (no signing)."""
    # Access the same port the gateway holds so the authenticated probes reuse
    # exactly one token source. Returns "" when the operator supplied none.
    port = gateway._read_auth  # type: ignore[attr-defined]
    if port is None:
        return ""
    return port.read_token(account_index=account_index, api_key_index=_READ_API_KEY_INDEX)


async def _amain() -> int:
    if not _truthy(os.environ.get("PURP_LIGHTER_SMOKE")):
        print("SKIPPED: set PURP_LIGHTER_SMOKE=1 to run")
        return 0

    raw_index = os.environ.get("PURP_LIGHTER_SMOKE_ACCOUNT_INDEX")
    if not raw_index:
        print(
            "SKIPPED: set PURP_LIGHTER_SMOKE_ACCOUNT_INDEX=<int> to run "
            "(no account index supplied)"
        )
        return 0
    try:
        account_index = int(raw_index)
    except ValueError:
        print(
            "SKIPPED: PURP_LIGHTER_SMOKE_ACCOUNT_INDEX must be an integer; "
            f"got {raw_index!r}"
        )
        return 0

    token = os.environ.get("PURP_LIGHTER_SMOKE_READ_TOKEN")
    has_token = bool(token)

    base_url = lighter_base_url("testnet")
    print("Robinhood Chain Lighter testnet smoke test (read-only)")
    print(f"  base_url         : {base_url}")
    print(f"  account_index    : {account_index}")
    print(f"  authenticated    : {'yes' if has_token else 'no (public reads only)'}")
    print(f"  l1_address        : {_redact_addr(None)} (redacted)")
    print("  checks:")

    read_auth = SmokeReadAuth(token)
    async with httpx.AsyncClient(timeout=15.0) as http:
        client = LighterReadClient(base_url=base_url, http=http)
        gateway = LighterReadGateway(client=client, read_auth=read_auth)
        results = await _run_checks(
            gateway,
            client,
            account_index=account_index,
            has_token=has_token,
        )

    passed = sum(1 for r in results if r.status == _PASS)
    failed = sum(1 for r in results if r.status == _FAIL)
    skipped = sum(1 for r in results if r.status == _SKIP)
    attempted = passed + failed
    public_failed = sum(1 for r in results if r.status == _FAIL and r.public)

    print(f"  {passed}/{attempted} checks passed ({skipped} skipped)")
    if public_failed:
        print(f"  RESULT: FAIL — {public_failed} reachable public check(s) failed")
    else:
        print("  RESULT: OK — all reachable public checks passed")

    return 1 if public_failed else 0


def main() -> int:
    # The report uses a couple of non-ASCII glyphs ("…", "—"); force UTF-8 so a
    # Windows cp1252 console renders them instead of mojibake.
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is not None:
            try:
                reconfigure(encoding="utf-8")
            except (ValueError, OSError):  # pragma: no cover - stream not retargetable
                pass
    return asyncio.run(_amain())


if __name__ == "__main__":
    raise SystemExit(main())
