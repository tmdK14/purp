# Environment: test
# CI/integration composition. Same LOCAL modules as testnet-staging but with
# minimal sizing and no external hostnames, used to run fmt/validate/plan +
# scanners in CI. NO APPLY. Region/platform remain placeholders.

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

variable "project_id" {
  type    = string
  default = "purp-test"
}
variable "region" {
  type    = string
  default = "us-central1"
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

module "services" {
  source     = "../../modules/project-services"
  project_id = var.project_id
}

module "network" {
  source     = "../../modules/network"
  project_id = var.project_id
  region     = var.region
  name       = "test"
}

module "iam" {
  source     = "../../modules/iam"
  project_id = var.project_id
}

module "kms" {
  source     = "../../modules/kms"
  project_id = var.project_id
  location   = var.region
  keyring    = "test"
}

module "secrets" {
  source     = "../../modules/secrets"
  project_id = var.project_id
  env        = "test"
}

module "postgres" {
  source          = "../../modules/postgres"
  project_id      = var.project_id
  region          = var.region
  instance_name   = "test-pg16"
  tier            = "db-custom-1-3840"
  private_network = module.network.vpc
  databases       = ["purp_test"]
}
