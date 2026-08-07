output "secret_ids" {
  description = "Map of secret name -> secret container id (no values)."
  value       = { for k, v in google_secret_manager_secret.secret : k => v.id }
}

output "secret_names" {
  description = "Map of secret name -> secret_id (for accessor wiring)."
  value       = { for k, v in google_secret_manager_secret.secret : k => v.secret_id }
}
