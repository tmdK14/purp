# Module: backup
# Purpose: Backup vault + backup plan for durable data (Cloud SQL / disks),
# supporting the PITR/RPO/RTO drill required before 6A completion (6A.2). The
# backup vault holds recovery data -> durable/stateful -> prevent_destroy = true,
# with enforced retention (immutable within the retention window).

resource "google_backup_dr_backup_vault" "vault" {
  provider        = google-beta
  project         = var.project_id
  location        = var.location
  backup_vault_id = var.vault_id

  # Minimum enforced retention: backups cannot be deleted before this window.
  backup_minimum_enforced_retention_duration = var.min_retention_duration

  lifecycle {
    prevent_destroy = true
  }
}

# Cloud SQL exports to a durable GCS bucket as a portable, off-instance backup
# (supports export/migration portability per plan6 report §10).
resource "google_storage_bucket" "sql_export" {
  count                       = var.enable_sql_export ? 1 : 0
  project                     = var.project_id
  name                        = var.sql_export_bucket_name
  location                    = var.location
  uniform_bucket_level_access = true
  public_access_prevention    = "enforced"
  force_destroy               = false

  versioning {
    enabled = true
  }

  retention_policy {
    retention_period = var.export_retention_days * 24 * 3600
  }

  lifecycle {
    prevent_destroy = true
  }
}
