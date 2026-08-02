variable "project_id" {
  description = "GCP project for the KMS keyring/keys."
  type        = string
}

variable "location" {
  description = "KMS location (region unselected in 6A.1; env supplies)."
  type        = string
}

variable "keyring" {
  description = "KMS keyring name (env-scoped: testnet vs future-mainnet separate)."
  type        = string
}

variable "keys" {
  description = "KEK definitions. CUSTODY METADATA ONLY — no key material here."
  type = list(object({
    name             = string
    purpose          = optional(string, "ENCRYPT_DECRYPT")
    algorithm        = optional(string, "GOOGLE_SYMMETRIC_ENCRYPTION")
    protection_level = optional(string, "SOFTWARE") # HSM reserved for future-mainnet
    rotation_period  = optional(string, "7776000s") # 90 days
  }))
  default = [
    { name = "signer-kek" },        # wraps the envelope DEK for the VSK
    { name = "state-cmek" },        # optional CMEK for Terraform state (gated)
    { name = "db-cmek" },           # optional CMEK for Cloud SQL (gated)
    { name = "secrets-cmek" },      # optional CMEK for Secret Manager (gated)
  ]
}

variable "key_grants" {
  description = "Least-privilege KMS key IAM grants (crypto ops only, no wildcards)."
  type = list(object({
    key    = string # references keys[].name
    member = string # serviceAccount:...
    role   = string # roles/cloudkms.cryptoKeyEncrypterDecrypter, etc.
  }))
  default = []
}
