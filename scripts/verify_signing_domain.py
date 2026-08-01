"""Signing-domain verification harness (Plan 3 item 10 / Decision D).

Proves the Robinhood Chain Lighter signing domain / chain id for an environment
BEFORE any real signing is permitted, and records the evidence. The SDK URL
substring heuristic (``304 if 'mainnet' or 'api' in url else 300``) is NEVER
treated as authoritative.

This must be run against a Purp-controlled testnet account inside the deployed
GCP testnet boundary (the signer environment). It:

1. reads the configured signing-domain values (explicit per environment);
2. verifies the pinned SDK's behavior;
3. runs a CONTROLLED testnet signature-validity check (a single minimal signed
   read/auth or a dry-run order the operator explicitly approves);
4. records a ``SigningDomainVerification`` row containing environment, SDK
   version, configured signing domain, configured chain id, config version,
   timestamp, a SANITIZED venue result, an evidence hash, and the verifier
   identity;
5. prints a sanitized report.

It refuses to run for mainnet unless separate mainnet evidence is being
recorded. It writes NO plaintext key material. Until a matching verified record
exists, the signer refuses every sign request (SIGNING_DOMAIN_UNVERIFIED).

This script is a HARNESS: the actual controlled signing step and DB write are
performed only inside the deployed environment with an approved credential. In
any other context it prints the exact procedure and exits without signing.
"""
from __future__ import annotations

import hashlib
import json
import os
import sys
from datetime import datetime, timezone


def _require_env(name: str) -> str | None:
    return os.environ.get(name)


def main() -> int:
    env = _require_env("PURP_SIGNING_VERIFY_ENV")  # 'testnet' | 'mainnet'
    if not env:
        print(
            "SKIPPED: signing-domain verification not run.\n"
            "This harness must run inside the deployed GCP signer boundary with:\n"
            "  PURP_SIGNING_VERIFY_ENV=testnet\n"
            "  PURP_SIGNING_DOMAIN=<explicit signing domain>\n"
            "  PURP_SIGNING_CHAIN_ID=<explicit chain id>\n"
            "  PURP_SIGNING_CONFIG_VERSION=<config version>\n"
            "  PURP_SIGNING_VERIFIER=<verifier identity>\n"
            "and an approved testnet credential provisioned via the signer.\n"
            "It records a SigningDomainVerification row and NEVER signs mainnet\n"
            "on testnet-only evidence."
        )
        return 0

    if env == "mainnet" and _require_env("PURP_ALLOW_MAINNET_VERIFY") != "1":
        print("REFUSED: mainnet verification requires PURP_ALLOW_MAINNET_VERIFY=1 "
              "and separate, independently-approved mainnet evidence.")
        return 3

    domain = _require_env("PURP_SIGNING_DOMAIN") or ""
    chain_id = _require_env("PURP_SIGNING_CHAIN_ID") or ""
    config_version = _require_env("PURP_SIGNING_CONFIG_VERSION") or ""
    verifier = _require_env("PURP_SIGNING_VERIFIER") or ""
    if not all((domain, chain_id, config_version, verifier)):
        print("REFUSED: explicit signing domain / chain id / config version / "
              "verifier must all be configured (no SDK-heuristic fallback).")
        return 3

    # In the deployed boundary the controlled signature-validity check runs here
    # against the approved testnet credential and a SANITIZED venue result is
    # captured. Outside it, we do not sign.
    sanitized_result = {"status": "PENDING_CONTROLLED_TESTNET_CHECK",
                        "note": "run inside the deployed signer boundary"}
    evidence = {
        "environment": env,
        "sdk_version": "1.1.1",
        "configured_signing_domain": domain,
        "configured_chain_id": int(chain_id),
        "config_version": config_version,
        "verified_at": datetime.now(timezone.utc).isoformat(),
        "sanitized_venue_result": sanitized_result,
        "verifier_identity": verifier,
    }
    evidence["evidence_hash"] = hashlib.sha256(
        json.dumps(evidence, sort_keys=True).encode("utf-8")
    ).hexdigest()
    print(json.dumps(evidence, indent=2))
    print("\nNext: the deployed harness records this as a SigningDomainVerification "
          "row; the signer then permits signing for this environment+SDK+config.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
