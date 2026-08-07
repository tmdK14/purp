variable "project_id" {
  description = "GCP project for the secret containers."
  type        = string
}

variable "env" {
  description = "Environment label applied to every secret container."
  type        = string
}

variable "secret_names" {
  description = "Secret CONTAINERS to declare. METADATA ONLY — never values."
  type = list(object({
    name            = string
    rotation_period = optional(string) # e.g. "7776000s"; null = no auto rotation
  }))
  default = [
    { name = "db-app-password" },
    { name = "db-signer-password" },
    { name = "db-controller-password" },
    { name = "signer-wrapped-vsk" }, # ciphertext container; value injected out-of-band
    { name = "cloudflare-api-token" },
    { name = "provider-webhook-secret" },
  ]

  # Guardrail: no variable named/keyed to smuggle plaintext.
  validation {
    condition = alltrue([
      for s in var.secret_names : !can(regex("(?i)secret_data|plaintext|value", s.name))
    ])
    error_message = "Secret container names must not imply embedded values."
  }
}

variable "replica_locations" {
  description = "User-managed replica locations; empty list = automatic replication."
  type        = list(string)
  default     = []
}

variable "cmek_key" {
  description = "Optional CMEK key for secrets at rest (GATED; null = Google-managed)."
  type        = string
  default     = null
}

variable "accessors" {
  description = "Least-privilege accessor bindings (secretAccessor only)."
  type = list(object({
    secret = string # references secret_names[].name
    member = string # serviceAccount:...
  }))
  default = []
}

variable "labels" {
  description = "Extra labels for secret containers (never secret values)."
  type        = map(string)
  default     = {}
}
