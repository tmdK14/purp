# Runbook: Signing-Domain Verification (Plan 3, Decision D)

## Purpose
Prove the RH Lighter signing domain / chain id per environment BEFORE any real
signing. The SDK URL heuristic (304/300) is never authoritative.

## Procedure
1. Deploy the signer to the GCP testnet boundary; provision a dedicated testnet
   credential (user L1 signature; Purp never holds the L1 key).
2. Configure explicit PURP_SIGNING_DOMAIN / PURP_SIGNING_CHAIN_ID /
   PURP_SIGNING_CONFIG_VERSION / PURP_SIGNING_VERIFIER.
3. Run `scripts/verify_signing_domain.py` inside the boundary; it performs the
   controlled testnet signature-validity check and records a
   SigningDomainVerification row (env, SDK, domain, chain id, config version,
   timestamp, sanitized result, evidence hash, verifier).
4. The signer now permits signing for that environment+SDK+config only.

## Mainnet
Requires its own independently-approved evidence. A testnet-verified value never
authorizes mainnet.

## Gate
`services/signer/tests/test_signing_domain_gate.py` proves the signer refuses
(SIGNING_DOMAIN_UNVERIFIED) without a matching record.
