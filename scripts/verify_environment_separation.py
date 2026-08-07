"""Environment-separation qualification (Plan 7, Phase 4 — read-only, offline).

Proves, against the real ``validate_production_config`` guard, that a production
configuration cannot silently inherit testnet/staging identity or enable
submission. Deterministic, no DB, no network. Exit 0 = all separations enforced;
exit 1 = a separation is missing (a real regression).

Asserted separations:
* production requires mainnet, and mainnet requires production (no half-config);
* testnet/staging URL markers are rejected in production endpoints;
* the staging Privy wallet id/address is rejected in production;
* order submission cannot be enabled in production;
* the mainnet signing-domain chain id is the mainnet value (466324), never a
  testnet chain (e.g. 46630).
"""
from __future__ import annotations

import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT / "apps" / "api"))

from app.config import Settings, validate_production_config  # noqa: E402
from app.venues.lighter import mainnet_facts as facts  # noqa: E402

# Known staging identity that must never appear in production (mirrors config).
_STAGING_PRIVY_WALLET_ID = "vbiny9l26yv62moct73vsxe6"
_STAGING_WALLET_ADDRESS = "0xD32b2AEF6c3e61e28f91CC4D75140542607D7b35"
_MAINNET_SIGNING_CHAIN_ID = 466324
_TESTNET_CHAIN_ID = 46630


def _valid(**overrides) -> Settings:
    base = dict(
        environment="production",
        lighter_environment="mainnet",
        mainnet_api_url="https://api.rh.lighter.xyz",
        mainnet_ws_url="wss://api.rh.lighter.xyz/stream",
        prod_privy_app_id="prod-privy-app-id",
        prod_privy_wallet_id="prod-wallet-id",
        prod_privy_wallet_address="0x1111111111111111111111111111111111111111",
        live_submission_enabled=False,
    )
    base.update(overrides)
    return Settings(**base)


def _expect_reject(label: str, settings: Settings, failures: list[str]) -> None:
    try:
        validate_production_config(settings)
    except RuntimeError:
        return  # correctly rejected
    failures.append(f"NOT REJECTED: {label}")


def _expect_accept(label: str, settings: Settings, failures: list[str]) -> None:
    try:
        validate_production_config(settings)
    except RuntimeError as exc:
        failures.append(f"UNEXPECTED REJECT: {label}: {exc}")


def main() -> int:
    failures: list[str] = []

    _expect_accept("valid production+mainnet", _valid(), failures)
    _expect_reject(
        "production without mainnet",
        _valid(lighter_environment="testnet"),
        failures,
    )
    _expect_reject(
        "testnet URL in production api",
        _valid(mainnet_api_url="https://api.testnet.lighter.xyz"),
        failures,
    )
    _expect_reject(
        "staging URL in production ws",
        _valid(mainnet_ws_url="wss://staging.lighter.xyz/stream"),
        failures,
    )
    _expect_reject(
        "staging Privy wallet id in production",
        _valid(prod_privy_wallet_id=_STAGING_PRIVY_WALLET_ID),
        failures,
    )
    _expect_reject(
        "staging wallet address in production",
        _valid(prod_privy_wallet_address=_STAGING_WALLET_ADDRESS),
        failures,
    )
    _expect_reject(
        "submission enabled in production",
        _valid(live_submission_enabled=True),
        failures,
    )

    # mainnet-without-production (staging selecting mainnet) must be rejected.
    try:
        bad = Settings(environment="staging", lighter_environment="mainnet")
        _expect_reject("mainnet without production", bad, failures)
    except Exception:
        # Some configs reject at construction; that is also a valid separation.
        pass

    # Signing-domain chain id is the mainnet value, never a testnet chain.
    if facts.SIGNING_DOMAIN_CHAIN_ID != _MAINNET_SIGNING_CHAIN_ID:
        failures.append(
            f"NOT REJECTED: signing chain id {facts.SIGNING_DOMAIN_CHAIN_ID} != mainnet"
        )
    if facts.SIGNING_DOMAIN_CHAIN_ID == _TESTNET_CHAIN_ID:
        failures.append("NOT REJECTED: signing chain id is a testnet chain")

    if failures:
        print("ENVIRONMENT SEPARATION: FAILURES:", file=sys.stderr)
        for f in failures:
            print(f"  {f}", file=sys.stderr)
        return 1
    print("ENVIRONMENT SEPARATION: all separations enforced")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
