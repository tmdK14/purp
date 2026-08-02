output "bucket" {
  description = "Self link of the Terraform state bucket."
  value       = google_storage_bucket.tfstate.self_link
}

output "bucket_name" {
  description = "Name of the Terraform state bucket (for backend.tf `bucket`)."
  value       = google_storage_bucket.tfstate.name
}

output "state_prefix_convention" {
  description = "Documented per-env prefix convention for the GCS backend."
  value = {
    local                 = "state/local"
    test                  = "state/test"
    testnet_staging       = "state/testnet-staging"
    prod_mainnet_disabled = "state/prod-mainnet-disabled"
  }
}
