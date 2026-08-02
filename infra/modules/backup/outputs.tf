output "vault_id" {
  description = "Backup vault id."
  value       = google_backup_dr_backup_vault.vault.id
}

output "sql_export_bucket" {
  description = "SQL export bucket name (null if disabled)."
  value       = try(google_storage_bucket.sql_export[0].name, null)
}
