# Runbook: Credential Compromise (Plan 3)

## Trigger
Confirmed or suspected compromise of a venue signing credential or the signer host.

## Immediate containment (revocation ordering — enforced in code)
1. Disable the signer policy (immediate, terminal for the version) -> no new signatures.
2. Cancel open orders.
3. Authoritative reconciliation.
4. Bounded reduce-only flatten ONLY on confirmed exposure (UNKNOWN alone: reconcile first).
5. Revoke/replace the venue credential (user L1 signature may be required).
6. Verify venue state; stay REVOCATION_PENDING until the venue confirms.
7. Notify the user (in-app/email/push interface).
8. Record immutable evidence.

Critical/credential incidents bypass the 45s grace and ALWAYS require manual recovery.

## Exposure verification
Reconciled venue state only; never assume flat.

## Recovery criteria
Manual only. A new credential + new signer policy version is required to reactivate.

## Evidence to preserve
Credential-lifecycle events, revocation records, signer decisions, halt incidents.
