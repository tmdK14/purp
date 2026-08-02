output "signer_forwarding_rule" {
  description = "Internal forwarding rule id for the signer (private, mTLS)."
  value       = google_compute_forwarding_rule.signer.id
}

output "signer_ip" {
  description = "Internal IP address of the signer ingress (no external IP)."
  value       = google_compute_forwarding_rule.signer.ip_address
}

output "gateway_forwarding_rule" {
  description = "Independent forwarding rule id for the emergency gateway."
  value       = google_compute_forwarding_rule.gateway.id
}

output "gateway_ip" {
  description = "Internal IP address of the gateway ingress (independent origin)."
  value       = google_compute_forwarding_rule.gateway.ip_address
}
