variable "project_id" {
  description = "GCP project for backup resources."
  type        = string
}

variable "location" {
  description = "Location for the backup vault and export bucket."
  type        = string
}

variable "vault_id" {
  description = "Backup vault id."
  type        = string
  default     = "purp-backup-vault"
}

variable "min_retention_duration" {
  description = "Minimum enforced retention (seconds, e.g. 1209600s = 14d)."
  type        = string
  default     = "1209600s"
}

variable "enable_sql_export" {
  description = "Create a durable GCS bucket for SQL exports."
  type        = bool
  default     = true
}

variable "sql_export_bucket_name" {
  description = "Name of the SQL export bucket (if enabled)."
  type        = string
  default     = null
}

variable "export_retention_days" {
  description = "Retention for SQL export objects."
  type        = number
  default     = 30
}
