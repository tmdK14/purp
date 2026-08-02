# Module: secrets
# Purpose: Declare Secret Manager secret CONTAINERS (metadata) ONLY.
#
# CRITICAL: This module NEVER creates a secret value / version with data. There
# is deliberately NO `google_secret_manager_secret_version` resource and NO
# `secret_data` argument anywhere. Values are injected out-of-band by an operator
# or a gated pipeline AFTER 6A.2 approval, never through Terraform state.
# (Enforced by policy/no_secret_data.rego.)
#
# Only replication policy, labels, rotation cadence metadata, optional CMEK, and
# least-privilege accessor IAM are declared here.

resource "google_secret_manager_secret" "secret" {
  for_each = { for s in var.secret_names : s.name => s }

  project   = var.project_id
  secret_id = each.value.name

  labels = merge(var.labels, { managed_by = "terraform", env = var.env })

  replication {
    dynamic "user_managed" {
      for_each = length(var.replica_locations) > 0 ? [1] : []
      content {
        dynamic "replicas" {
          for_each = var.replica_locations
          content {
            location = replicas.value
            # Optional CMEK per replica (gated; null = Google-managed).
            dynamic "customer_managed_encryption" {
              for_each = var.cmek_key == null ? [] : [var.cmek_key]
              content {
                kms_key_name = customer_managed_encryption.value
              }
            }
          }
        }
      }
    }
    dynamic "auto" {
      for_each = length(var.replica_locations) == 0 ? [1] : []
      content {}
    }
  }

  # Rotation cadence is tracked operationally (env/secret registry), NOT as a
  # Terraform `rotation` block: the google_secret_manager_secret schema requires
  # `topics` (a Pub/Sub notification target) whenever `rotation` is set, which
  # would pull an out-of-scope Pub/Sub topic into this metadata-only module. The
  # rotation owner + cadence live in `docs/live-trading/plan6-environments.md`.

  # A change of secret_id would orphan the container; guard against accidental
  # replacement of a live secret container.
  lifecycle {
    prevent_destroy = true
    precondition {
      # Defensive: reject any attempt to smuggle data through labels.
      condition     = !contains(keys(var.labels), "secret_data")
      error_message = "Secret values must never be passed to this module."
    }
  }
}

# Least-privilege accessor bindings (secretAccessor only, named SAs, no wildcard).
resource "google_secret_manager_secret_iam_member" "accessor" {
  for_each = { for a in var.accessors : "${a.secret}:${a.member}" => a }

  project   = var.project_id
  secret_id = google_secret_manager_secret.secret[each.value.secret].secret_id
  role      = "roles/secretmanager.secretAccessor"
  member    = each.value.member
}
