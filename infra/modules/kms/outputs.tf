output "keyring_id" {
  description = "The KMS keyring id."
  value       = google_kms_key_ring.ring.id
}

output "key_ids" {
  description = "Map of key name -> crypto key id (for CMEK references; gated)."
  value       = { for k, v in google_kms_crypto_key.key : k => v.id }
}
