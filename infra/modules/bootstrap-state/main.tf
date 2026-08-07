# Module: bootstrap-state
# Purpose: Create the GCS bucket that stores Terraform remote state. This is a
# GATED 6A.2 bootstrap resource — it is applied ONCE, with local state, BEFORE
# the GCS backend in infra/backend.tf is uncommented. Never destroyed.
#
# Durable/stateful -> prevent_destroy = true. Versioning + retention protect
# against state loss/corruption. CMEK is optional and gated (default off).

resource "google_storage_bucket" "tfstate" {
  project                     = var.project_id
  name                        = var.bucket_name
  location                    = var.location
  storage_class               = "STANDARD"
  uniform_bucket_level_access = true
  public_access_prevention    = "enforced"
  force_destroy               = false

  versioning {
    enabled = true
  }

  # Keep a bounded number of noncurrent state versions for recovery without
  # unbounded growth.
  lifecycle_rule {
    condition {
      num_newer_versions = var.retention_versions
    }
    action {
      type = "Delete"
    }
  }

  lifecycle_rule {
    condition {
      days_since_noncurrent_time = var.retention_days
    }
    action {
      type = "Delete"
    }
  }

  # CMEK is gated: only wire encryption when a key is supplied (see modules/kms).
  dynamic "encryption" {
    for_each = var.cmek_key == null ? [] : [var.cmek_key]
    content {
      default_kms_key_name = encryption.value
    }
  }

  # Durable state store: must never be destroyed by a plan.
  lifecycle {
    prevent_destroy = true
  }
}

# Access log bucket for state-bucket auditing (also durable).
resource "google_storage_bucket" "tfstate_logs" {
  count                       = var.enable_access_logs ? 1 : 0
  project                     = var.project_id
  name                        = "${var.bucket_name}-logs"
  location                    = var.location
  storage_class               = "STANDARD"
  uniform_bucket_level_access = true
  public_access_prevention    = "enforced"
  force_destroy               = false

  lifecycle_rule {
    condition {
      age = var.log_retention_days
    }
    action {
      type = "Delete"
    }
  }

  lifecycle {
    prevent_destroy = true
  }
}
