output "sa_emails" {
  description = "Map of account_id -> service account email."
  value       = { for k, sa in google_service_account.sa : k => sa.email }
}

output "sa_names" {
  description = "Map of account_id -> fully-qualified SA resource name."
  value       = { for k, sa in google_service_account.sa : k => sa.name }
}
