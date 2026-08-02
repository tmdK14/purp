# Environment: testnet-staging
# The cost-modeled, plan-validated target environment for Plan 6A.1. Composes the
# LOCAL modules only (source = "../../modules/<name>"). NO APPLY in 6A.1:
#   terraform init -backend=false && terraform validate && terraform plan -refresh=false
#
# Region / compute platform / DB host / billing account remain BLOCKED_REQUIRED
# (human-owned). They are surfaced as variables with placeholder defaults so the
# plan is reviewable; a named owner sets real values at the 6A.2 gate.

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

variable "project_id" { type = string }
variable "project_number" { type = string }
variable "region" { type = string } # BLOCKED_REQUIRED: unselected in 6A.1
variable "compute_platform" {
  type    = string
  default = "cloud_run" # candidate default; NOT the final selection
}
variable "billing_account" {
  type    = string
  default = "BILLING_ACCOUNT_BLOCKED_REQUIRED"
}
variable "cloudflare_account_id" { type = string }
variable "cloudflare_zone_id" { type = string }
variable "enable_cmek" {
  type    = bool
  default = false # CMEK gated; Google-managed keys until a key is approved
}

provider "google" {
  project = var.project_id
  region  = var.region
}
provider "google-beta" {
  project = var.project_id
  region  = var.region
}
# Cloudflare API token comes from CLOUDFLARE_API_TOKEN env var (never hardcoded).
provider "cloudflare" {}

module "services" {
  source     = "../../modules/project-services"
  project_id = var.project_id
}

module "network" {
  source     = "../../modules/network"
  project_id = var.project_id
  region     = var.region
  name       = "testnet-staging"
}

module "iam" {
  source     = "../../modules/iam"
  project_id = var.project_id
  # Least-privilege bindings only; NO roles/owner. Concrete role scoping is added
  # per service at the 6A.2 gate.
  bindings = [
    { member_sa = "purp-api", role = "roles/cloudsql.client" },
    { member_sa = "purp-signer", role = "roles/cloudsql.client" },
    { member_sa = "purp-signer", role = "roles/cloudkms.cryptoKeyEncrypterDecrypter" },
    { member_sa = "purp-controller", role = "roles/cloudsql.client" },
    { member_sa = "purp-signer", role = "roles/secretmanager.secretAccessor" },
  ]
}

module "kms" {
  source     = "../../modules/kms"
  project_id = var.project_id
  location   = var.region
  keyring    = "testnet-staging" # SEPARATE from any future-mainnet keyring
  keys = [
    { name = "signer-kek" },
    { name = "state-cmek" },
    { name = "db-cmek" },
    { name = "secrets-cmek" },
  ]
}

module "secrets" {
  source     = "../../modules/secrets"
  project_id = var.project_id
  env        = "testnet-staging"
  # CONTAINERS ONLY — no values. Accessors wire least-privilege at 6A.2.
  cmek_key = var.enable_cmek ? module.kms.key_ids["secrets-cmek"] : null
}

module "postgres" {
  source          = "../../modules/postgres"
  project_id      = var.project_id
  region          = var.region
  instance_name   = "testnet-staging-pg16"
  version         = "16"
  tier            = "db-custom-2-7680"
  ha              = false
  pitr            = true
  private_network = module.network.vpc
  databases       = ["purp_testnet"]
  cmek_key        = var.enable_cmek ? module.kms.key_ids["db-cmek"] : null
}

# Compute is parameterized; the signer is private + mTLS with no scale-to-zero.
module "signer" {
  source                = "../../modules/compute"
  platform              = var.compute_platform
  project_id            = var.project_id
  region                = var.region
  service_name          = "purp-signer"
  image                 = "REGISTRY/purp-signer:TAG" # set at 6A.2
  service_account_email = module.iam.sa_emails["purp-signer"]
  private_ingress       = true # NEVER public
  mtls                  = true
  vpc_connector         = module.network.connector
  subnetwork            = module.network.private_subnet
  secret_env = {
    PURP_SIGNER_KMS_KEY = module.secrets.secret_names["signer-wrapped-vsk"]
  }
}

module "gateway" {
  source                = "../../modules/compute"
  platform              = var.compute_platform
  project_id            = var.project_id
  region                = var.region
  service_name          = "purp-gateway"
  image                 = "REGISTRY/purp-gateway:TAG"
  service_account_email = module.iam.sa_emails["purp-gateway"]
  private_ingress       = true
  mtls                  = true
  vpc_connector         = module.network.connector
  subnetwork            = module.network.gateway_subnet # independent origin
}

module "lb" {
  source         = "../../modules/lb-ingress"
  project_id     = var.project_id
  region         = var.region
  name           = "testnet-staging"
  network        = module.network.vpc
  private_subnet = module.network.private_subnet
  gateway_subnet = module.network.gateway_subnet
  mtls           = true
  signer_public  = false # guarded: signer never public
}

module "dns_tls" {
  source     = "../../modules/dns-tls"
  project_id = var.project_id
  region     = var.region
  env        = "testnet-staging"
  zone_name  = "testnet-staging-internal"
  dns_name   = "internal.testnet.purp.win."
  visibility = "private"
  network    = module.network.vpc
}

module "cloudflare" {
  source       = "../../modules/cloudflare"
  account_id   = var.cloudflare_account_id
  zone_id      = var.cloudflare_zone_id
  app_hostname = "app.testnet.purp.win"
  web_hostname = "testnet.purp.win"
}

module "logsink" {
  source     = "../../modules/logsink"
  project_id = var.project_id
  location   = var.region
}

module "monitoring" {
  source     = "../../modules/monitoring"
  project_id = var.project_id
  env        = "testnet-staging"
  uptime_checks = [
    { display_name = "signer-internal", host = "signer.internal.testnet.purp.win", internal = true },
  ]
}

module "alerting" {
  source     = "../../modules/alerting"
  project_id = var.project_id
}

module "backup" {
  source                 = "../../modules/backup"
  project_id             = var.project_id
  location               = var.region
  sql_export_bucket_name = "${var.project_id}-testnet-sql-exports"
}

module "budget" {
  source          = "../../modules/budget"
  billing_account = var.billing_account
  project_number  = var.project_number
  display_name    = "purp-testnet-staging"
  monthly_amount  = 300
}
