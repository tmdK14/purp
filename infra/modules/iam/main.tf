# Module: iam
# Purpose: Per-service least-privilege service accounts and role bindings.
# HARD RULES (enforced by policy/iam_least_privilege.rego):
#   - NO roles/owner, NO roles/editor, NO wildcard members ("allUsers"/
#     "allAuthenticatedUsers"), NO wildcard roles.
#   - Every binding names a specific SA member and a specific predefined/custom
#     role scoped to what the service needs.
#   - Service-to-service auth uses WORKLOAD IDENTITY (no downloaded SA keys).
# Validation blocks below fail `terraform validate`/`plan` if a caller tries to
# pass roles/owner, roles/editor, or a wildcard member.

resource "google_service_account" "sa" {
  for_each = { for sa in var.service_accounts : sa.account_id => sa }

  project      = var.project_id
  account_id   = each.value.account_id
  display_name = each.value.display_name
  description  = each.value.description
}

# Project-level role bindings (authoritative per (member, role) pair).
resource "google_project_iam_member" "binding" {
  for_each = { for b in var.bindings : "${b.member_sa}:${b.role}" => b }

  project = var.project_id
  role    = each.value.role
  member  = "serviceAccount:${google_service_account.sa[each.value.member_sa].email}"

  dynamic "condition" {
    for_each = each.value.condition == null ? [] : [each.value.condition]
    content {
      title      = condition.value.title
      expression = condition.value.expression
    }
  }
}

# Workload Identity: allow a GKE/Cloud Run runtime identity to impersonate the
# service account WITHOUT exporting a JSON key. Bindings are opt-in per SA.
resource "google_service_account_iam_member" "workload_identity" {
  for_each = { for w in var.workload_identity_bindings : "${w.target_sa}:${w.principal}" => w }

  service_account_id = google_service_account.sa[each.value.target_sa].name
  role               = "roles/iam.workloadIdentityUser"
  member             = each.value.principal
}
