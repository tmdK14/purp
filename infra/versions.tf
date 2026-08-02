# Terraform + provider version constraints for the whole `infra/` tree.
#
# Constraints only. Exact patch versions are locked by `terraform providers lock`
# in CI and committed to `.terraform.lock.hcl` (multi-platform hashes). A repo
# check fails if the lock file is missing or stale. See docs/live-trading/
# plan6a1-execution-manifest.md ("Terraform version + provider pins").
#
# Root modules re-declare `required_providers` only if they need a provider the
# module tree does not already surface; child modules inherit these constraints.

terraform {
  required_version = "~> 1.9"

  required_providers {
    google = {
      source  = "hashicorp/google"
      version = "~> 6.0"
    }
    google-beta = {
      source  = "hashicorp/google-beta"
      version = "~> 6.0"
    }
    cloudflare = {
      source  = "cloudflare/cloudflare"
      version = "~> 4.0"
    }
    random = {
      source  = "hashicorp/random"
      version = "~> 3.6"
    }
    time = {
      source  = "hashicorp/time"
      version = "~> 0.12"
    }
  }
}
