variable "project_id" {
  description = "GCP project for the service accounts and bindings."
  type        = string
}

variable "service_accounts" {
  description = "Least-privilege service accounts to create (one per service)."
  type = list(object({
    account_id   = string
    display_name = string
    description  = optional(string, "")
  }))
  default = [
    { account_id = "purp-signer", display_name = "Purp Signer (private, mTLS)", description = "Signs venue orders; no public ingress." },
    { account_id = "purp-controller", display_name = "Purp Emergency Controller", description = "Halt/flatten/revoke authority." },
    { account_id = "purp-gateway", display_name = "Purp Emergency Gateway", description = "Independent origin; no signing capability." },
    { account_id = "purp-api", display_name = "Purp API backend", description = "Public API; no signing capability." },
  ]
}

variable "bindings" {
  description = "Project IAM bindings. role MUST NOT be owner/editor or a wildcard."
  type = list(object({
    member_sa = string # references service_accounts[].account_id
    role      = string
    condition = optional(object({
      title      = string
      expression = string
    }))
  }))
  default = []

  # Least-privilege guardrail (in addition to policy/iam_least_privilege.rego).
  validation {
    condition = alltrue([
      for b in var.bindings :
      !contains(["roles/owner", "roles/editor"], b.role)
    ])
    error_message = "roles/owner and roles/editor are forbidden (least privilege)."
  }
  validation {
    condition = alltrue([
      for b in var.bindings :
      !can(regex("[*]", b.role))
    ])
    error_message = "Wildcard roles are forbidden."
  }
}

variable "workload_identity_bindings" {
  description = "Workload Identity impersonation bindings (no exported SA keys)."
  type = list(object({
    target_sa = string # references service_accounts[].account_id
    principal = string # e.g. serviceAccount:PROJECT.svc.id.goog[ns/ksa]
  }))
  default = []

  validation {
    condition = alltrue([
      for w in var.workload_identity_bindings :
      !can(regex("allUsers|allAuthenticatedUsers", w.principal))
    ])
    error_message = "Wildcard members (allUsers/allAuthenticatedUsers) are forbidden."
  }
}
