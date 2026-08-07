# Environment: local
# Inert local/dev composition. Intended for `terraform init -backend=false` +
# `validate`/`plan -refresh=false` only — it provisions nothing here. It exercises
# the module interfaces against placeholder inputs so drift in module contracts is
# caught early. No real project/region/credentials are assumed.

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
  default = "purp-local"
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

# Only the no-side-effect, contract-checking modules are wired locally.
module "services" {
  source     = "../../modules/project-services"
  project_id = var.project_id
}

module "network" {
  source     = "../../modules/network"
  project_id = var.project_id
  region     = var.region
  name       = "local"
}

module "iam" {
  source     = "../../modules/iam"
  project_id = var.project_id
}
