output "vpc" {
  description = "The VPC network id."
  value       = google_compute_network.vpc.id
}

output "private_subnet" {
  description = "The private services subnet id."
  value       = google_compute_subnetwork.private.id
}

output "gateway_subnet" {
  description = "The independent emergency-gateway subnet id."
  value       = google_compute_subnetwork.gateway.id
}

output "connector" {
  description = "Serverless VPC access connector id."
  value       = google_vpc_access_connector.connector.id
}

output "nat_ip" {
  description = "Reserved static egress IP (for venue allowlisting)."
  value       = google_compute_address.nat.address
}

output "psa_connection" {
  description = "Private Service Access connection (Cloud SQL private IP peering)."
  value       = google_service_networking_connection.psa.network
}
