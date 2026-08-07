"""Purp trading core — shared deterministic logic (Plan 3).

This package holds the pure, side-effect-free trading logic that BOTH the public
API and the isolated signer must run identically:

- canonical signer contracts + canonical hashing (``canonical``);
- the closed transaction allowlist request types (``signer_contracts``);
- protected order-type and reduce-only validation (``order_validation``);
- mandate and effective-limit calculation (``mandate``);
- protective precision and slippage quantization (``precision``);
- rejection codes (``codes``);
- deposit lifecycle state machine (``funding_states``, Plan 4);
- high-water-mark performance-fee accounting (``fees``, Plan 4; governed by its
  own ``ACCOUNTING_RULESET_VERSION``).

The API may evaluate early for UX, but the signer independently rebuilds the
context from authoritative records and reruns these exact functions. Every
signing decision records :data:`RULESET_VERSION` so the enforcing ruleset is
auditable and the two sides can be proven identical.

The package depends only on the Python standard library so it can be installed
into the isolated signer environment with no heavy transitive dependencies.
"""

# Bump on ANY change to the enforced rules, contracts, or calculations here.
# Recorded in every RiskEvaluation and SignerDecision.
RULESET_VERSION = "1.1.0"  # evaluator rules + emergency planner now part of the enforced set
