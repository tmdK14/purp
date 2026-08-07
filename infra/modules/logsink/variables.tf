variable "project_id" {
  description = "GCP project for the log sink and bucket."
  type        = string
}

variable "location" {
  description = "Location for the log bucket / export bucket."
  type        = string
}

variable "bucket_id" {
  description = "Log bucket id (durable audit store)."
  type        = string
  default     = "audit-logs"
}

variable "retention_days" {
  description = "Retention for audit logs (locked)."
  type        = number
  default     = 400
}

variable "locked" {
  description = "Lock retention so it cannot be shortened or the bucket deleted early."
  type        = bool
  default     = true
}

variable "sink_name" {
  description = "Name of the logging sink."
  type        = string
  default     = "audit-sink"
}

variable "filter" {
  description = "Log filter for the sink (audit + security logs)."
  type        = string
  default     = "logName:\"cloudaudit.googleapis.com\" OR severity>=WARNING"
}

variable "enable_gcs_export" {
  description = "Also export logs to a durable GCS bucket."
  type        = bool
  default     = false
}

variable "export_bucket_name" {
  description = "GCS export bucket name (if enable_gcs_export)."
  type        = string
  default     = null
}
