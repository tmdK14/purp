-- Least-privilege database roles for the isolated signer and emergency
-- controller (Plan 3). These roles are provisioned per environment (testnet /
-- mainnet have SEPARATE databases or schemas and SEPARATE roles). Neither role
-- may read or write user / strategy / mandate / balance / order / fill / fee
-- records directly; each may only READ the verification records it needs and
-- READ the verification + venue-order/position/balance rows it needs, and
-- APPEND to its own tables.
--
-- Apply with a privileged migration/admin role, NOT from the services.

-- =========================================================================
-- Signer role: reads what it must independently verify; appends only signer
-- request/decision/credential-lifecycle/risk-evaluation/signing-domain rows.
-- =========================================================================
CREATE ROLE purp_signer_ro_rw NOLOGIN;

-- READ-ONLY verification inputs.
GRANT SELECT ON
    live_agents,
    risk_mandate_versions,
    effective_risk_authorizations,
    agent_versions,
    live_signer_policies,
    live_wrapped_credentials,
    live_agent_workflow_locks,           -- fencing generation (read)
    live_reconciliation_incidents,        -- reconciliation summary
    live_venue_orders,                    -- UNKNOWN-order status
    live_signing_domain_verifications
TO purp_signer_ro_rw;

-- APPEND-ONLY signer tables.
GRANT INSERT ON
    live_signing_requests,
    live_signer_decisions,
    live_risk_evaluations,
    live_credential_lifecycle_events
TO purp_signer_ro_rw;

-- Explicitly NO update/delete on user/strategy/mandate/balance/order/fill/fee.
-- (No GRANT is issued for those tables, so access is denied by default.)

-- =========================================================================
-- Emergency-controller role: reads policy + reconciliation + venue-order
-- state; appends halt/quorum/emergency-attempt/recovery/revocation rows.
-- =========================================================================
CREATE ROLE purp_emergency_ro_rw NOLOGIN;

GRANT SELECT ON
    live_agents,
    risk_mandate_versions,
    effective_risk_authorizations,
    live_signer_policies,
    live_agent_workflow_locks,
    live_reconciliation_incidents,
    live_venue_orders,
    live_position_snapshots,
    live_balance_snapshots
TO purp_emergency_ro_rw;

GRANT INSERT ON
    live_halt_incidents,
    live_health_quorum_observations,
    live_emergency_exit_attempts,
    live_recovery_observations,
    live_recovery_decisions,
    live_revocation_records
TO purp_emergency_ro_rw;

-- The emergency controller may UPDATE only the narrow mutable status columns of
-- its own operational rows (enforced at the app layer by the immutability guard
-- whitelist; column-level GRANTs pin it at the DB layer too).
GRANT UPDATE (resolved, resolved_at) ON live_halt_incidents TO purp_emergency_ro_rw;
GRANT UPDATE (status, venue_confirmed, user_action_required, updated_at)
    ON live_revocation_records TO purp_emergency_ro_rw;
GRANT UPDATE (status, disabled_at) ON live_signer_policies TO purp_emergency_ro_rw;
