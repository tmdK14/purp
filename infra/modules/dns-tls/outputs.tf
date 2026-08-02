output "zone_id" {
  description = "Managed DNS zone id."
  value       = google_dns_managed_zone.zone.id
}

output "name_servers" {
  description = "Authoritative name servers for the zone."
  value       = google_dns_managed_zone.zone.name_servers
}

output "certificate_ids" {
  description = "Map of certificate name -> Certificate Manager id."
  value       = { for k, c in google_certificate_manager_certificate.server : k => c.id }
}

output "mtls_trust_config_id" {
  description = "Trust config id for signer mTLS (null if disabled)."
  value       = try(google_certificate_manager_trust_config.mtls[0].id, null)
}
