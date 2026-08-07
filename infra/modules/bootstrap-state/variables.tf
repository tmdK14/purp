variable "project_id" {
  description = "GCP project that owns the Terraform state bucket."
  type        = string
}

variable "location" {
  description = "Bucket location (region or multi-region). Region unselected in 6A.1."
  type        = string
}

variable "bucket_name" {
  description = "Globally-unique name of the Terraform state bucket."
  type        = string
}

variable "retention_days" {
  description = "Days to keep noncurrent state versions before deletion."
  type        = number
  default     = 90
}

variable "retention_versions" {
  description = "Max number of noncurrent state versions to retain."
  type        = number
  default     = 30
}

variable "cmek_key" {
  description = "Optional CMEK key id for state at rest (GATED; null = Google-managed)."
  type        = string
  default     = null
}

variable "enable_access_logs" {
  description = "Create a companion access-log bucket for state auditing."
  type        = bool
  default     = true
}

variable "log_retention_days" {
  description = "Retention for the access-log bucket objects."
  type        = number
  default     = 365
}
