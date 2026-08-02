# Environment: prod-mainnet-disabled
# The production shell with MAINNET DISABLED BY DEFAULT. Enabling mainnet is a
# Plan 7 concern and a human decision; there is deliberately NO
# `future-mainnet-enabled` directory in 6A. `mainnet_enabled` defaults to false,
# and every mainnet-only / production compute + signing resource is gated behind
# it (count = 0 while disabled). NO APPLY in 6A.1.
#
# The mainnet-disabled default is enforced by policy/mainnet_disabled_default.rego.

terraform {
  required_version = "~> 1.9"
  required_providers {
    google      = { source = "hashicorp/google", version = "~> 6.0" }
    google-beta = { source = "hashicorp/google-beta", version = "~> 6.0" }
    cloudflare  = { source = "cloudflare/cloudflare", version = "~> 4.0" }
    random      = { source = "hashicorp/random", version = "~> 3.6" }
    time        = { source = "hashicorp/time", version = "~> 0.12" }
  }
}

variable "mainnet_enabled" {
  description = "Mainnet MUST default to false in 6A (Plan 7 human decision to flip)."
  type        = bool
  default     = false
}

variable "project_id" { type = string }
variable "project_number" { type = string }
variable "region" { type = string } # BLOCKED_REQUIRED
variable "compute_platform" {
  type    = string
  default = "confidential_vm" # candidate for mainnet signer custody; NOT selected
}

provider "google" {
  project = var.project_id
  region  = var.region
}
provider "google-beta" {
  project = var.project_id
  region  = var.region
}
provider "cloudflare" {}

# Baseline (always-on) production scaffolding: project services + network + IAM.
module "services" {
  source     = "../../modules/project-services"
  project_id = var.project_id
}

module "network" {
  source     = "../../modules/network"
  project_id = var.project_id
  region     = var.region
  name       = "prod"
}

module "iam" {
  source     = "../../modules/iam"
  project_id = var.project_id
}

# Mainnet KMS keyring — SEPARATE from testnet. Count-gated (Plan 6A.1 security
# review): while mainnet_enabled = false NOTHING mainnet materializes, including
# the keyring container. The custody design stays reviewable in code/plan.
module "kms" {
  count      = var.mainnet_enabled ? 1 : 0
  source     = "../../modules/kms"
  project_id = var.project_id
  location   = var.region
  keyring    = "prod-mainnet"
  keys = [
    # future-mainnet signer KEK is HSM-backed unless the SDK compatibility report
    # proves otherwise (plan6 report §11).
    { name = "signer-kek", protection_level = "HSM" },
  ]
}

# ---- MAINNET-GATED resources (count = 0 while mainnet_enabled = false) -------
# These compose the same LOCAL modules but only materialize when a named human
# owner flips mainnet_enabled in Plan 7 (never in 6A).

module "mainnet_postgres" {
  source          = "../../modules/postgres"
  count           = var.mainnet_enabled ? 1 : 0
  project_id      = var.project_id
  region          = var.region
  instance_name   = "prod-mainnet-pg16"
  pg_version      = "16"
  tier            = "db-custom-4-15360"
  ha              = true
  pitr            = true
  private_network = module.network.vpc
  databases       = ["purp_mainnet"]
}

module "mainnet_signer" {
  source                = "../../modules/compute"
  count                 = var.mainnet_enabled ? 1 : 0
  platform              = var.compute_platform
  project_id            = var.project_id
  region                = var.region
  service_name          = "purp-signer-mainnet"
  image                 = "REGISTRY/purp-signer:MAINNET_TAG"
  service_account_email = module.iam.sa_emails["purp-signer"]
  private_ingress       = true
  mtls                  = true
  subnetwork            = module.network.private_subnet
}

output "mainnet_enabled" {
  description = "Whether mainnet resources are active (must be false in 6A)."
  value       = var.mainnet_enabled
}
