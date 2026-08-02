# Module: logsink
# Purpose: Export logs to a DURABLE, retention-locked log bucket for audit
# (Group 13). The log bucket is stateful/durable -> prevent_destroy = true, and
# retention is locked. A dedicated sink routes security/audit logs. The sink's
# writer identity is granted least-privilege write access to the destination.
#
# IMPORTANT: Redaction happens in the application (apps/api/app/v1/redaction.py);
# this sink assumes already-redacted logs. It is an audit trail, not a place to
# store secrets.

resource "google_logging_project_bucket_config" "audit" {
  project        = var.project_id
  location       = var.location
  bucket_id      = var.bucket_id
  retention_days = var.retention_days
  locked         = var.locked # retention lock: cannot shorten/delete early

  lifecycle {
    prevent_destroy = true
  }
}

resource "google_logging_project_sink" "sink" {
  project     = var.project_id
  name        = var.sink_name
  destination = "logging.googleapis.com/projects/${var.project_id}/locations/${var.location}/buckets/${google_logging_project_bucket_config.audit.bucket_id}"
  filter      = var.filter

  # Use a dedicated writer identity (least privilege) for the sink.
  unique_writer_identity = true

  lifecycle {
    prevent_destroy = true
  }
}

# Optional export to GCS for long-term/off-platform retention (also durable).
resource "google_storage_bucket" "export" {
  count                       = var.enable_gcs_export ? 1 : 0
  project                     = var.project_id
  name                        = var.export_bucket_name
  location                    = var.location
  uniform_bucket_level_access = true
  public_access_prevention    = "enforced"
  force_destroy               = false

  retention_policy {
    retention_period = var.retention_days * 24 * 3600
  }

  lifecycle {
    prevent_destroy = true
  }
}
