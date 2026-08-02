# The backup module uses the google-beta provider (Backup-DR vault). Declaring
# the provider requirement here lets the root module pass its configured
# google-beta provider through. Version constraint matches infra/versions.tf.
terraform {
  required_providers {
    google = {
      source  = "hashicorp/google"
      version = "~> 6.0"
    }
    google-beta = {
      source  = "hashicorp/google-beta"
      version = "~> 6.0"
    }
  }
}
