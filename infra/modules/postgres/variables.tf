variable "project_id" {
  description = "GCP project for the Cloud SQL instance."
  type        = string
}

variable "region" {
  description = "Region for the instance (unapproved in 6A.1; env supplies)."
  type        = string
}

variable "instance_name" {
  description = "Cloud SQL instance name (env-scoped)."
  type        = string
}

variable "pg_version" {
  description = "PostgreSQL major version. MUST be 16 (Decision 8)."
  type        = string
  default     = "16"

  validation {
    condition     = var.pg_version == "16"
    error_message = "Only PostgreSQL 16 is approved (Decision 8)."
  }
}

variable "tier" {
  description = "Machine tier (e.g. db-custom-2-7680). Env-scoped for cost control."
  type        = string
  default     = "db-custom-2-7680"
}

variable "ha" {
  description = "Regional HA (true) vs zonal (false)."
  type        = bool
  default     = false
}

variable "pitr" {
  description = "Enable point-in-time recovery (write-ahead log archiving)."
  type        = bool
  default     = true
}

variable "pitr_log_retention_days" {
  description = "Transaction-log retention window for PITR."
  type        = number
  default     = 7
}

variable "retained_backups" {
  description = "Number of automated backups to retain."
  type        = number
  default     = 14
}

variable "disk_size_gb" {
  description = "Initial data disk size (auto-resizes upward)."
  type        = number
  default     = 20
}

variable "private_network" {
  description = "VPC self-link for private IP (from modules/network.vpc)."
  type        = string
}

variable "databases" {
  description = "Logical databases (testnet vs future-mainnet stay separate)."
  type        = list(string)
  default     = ["purp_testnet"]
}

variable "role_names" {
  description = "Intended least-priv role names (provisioned via db_roles.sql, not TF)."
  type        = list(string)
  default     = ["purp_signer_ro_rw", "purp_emergency_ro_rw", "purp_app_dml", "purp_migrations_ddl", "purp_readonly_ops"]
}

variable "cmek_key" {
  description = "Optional CMEK key for the instance (GATED; null = Google-managed)."
  type        = string
  default     = null
}
