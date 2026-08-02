# Remote state backend — INTENTIONALLY COMMENTED OUT for Plan 6A.1.
#
# NO-APPLY / NO-REMOTE-STATE ENFORCEMENT
# --------------------------------------
# In 6A.1 every environment is initialized with:
#
#     terraform init -backend=false
#
# so Terraform uses ephemeral local state that is never committed and never
# migrated to a bucket. No remote state is touched. The block below is a
# DESIGN REFERENCE for how the GCS backend will be wired at the 6A.2 gate.
#
# The state bucket itself is a GATED 6A.2 BOOTSTRAP RESOURCE defined in
# `modules/bootstrap-state` (prevent_destroy = true). It must be created and
# approved before this backend is uncommented. The bucket is NOT created by a
# hidden init script — it is a first-class, separately reviewable plan.
#
# Per-environment isolation is achieved with a distinct `prefix` per env
# (charter §8). Suggested convention (finalized at 6A.2):
#
#   envs/local                -> prefix = "state/local"
#   envs/test                 -> prefix = "state/test"
#   envs/testnet-staging      -> prefix = "state/testnet-staging"
#   envs/prod-mainnet-disabled-> prefix = "state/prod-mainnet-disabled"
#
# Each root module supplies its own `prefix`; the bucket is shared, the prefixes
# are not. Bucket name is the output of `modules/bootstrap-state`.
#
# terraform {
#   backend "gcs" {
#     bucket = "REPLACE_WITH_bootstrap-state.bucket_name" # 6A.2 output
#     prefix = "state/testnet-staging"                    # per-env, set in each env
#     # Optional CMEK for state at rest (gated; see modules/kms):
#     # encryption_key = "REPLACE_WITH_kms.state_key_id"
#   }
# }
