# Module: postgres
# Purpose: Managed PostgreSQL 16 (Cloud SQL) with PRIVATE IP only, TLS required,
# PITR/backups, and least-privilege database roles matching services/signer/
# db_roles.sql. HOST + REGION are unapproved (plan6 report §10) — this module is
# the GCP Cloud SQL candidate; the env supplies region/tier/ha and can disable
# it if a different host is selected.
#
# Durable/stateful -> prevent_destroy = true. deletion_protection also enabled.
# PostgreSQL 16 is fixed (Decision 8): database_version = "POSTGRES_16".

resource "google_sql_database_instance" "pg" {
  project          = var.project_id
  name             = var.instance_name
  region           = var.region
  database_version = "POSTGRES_16"

  # Cloud SQL native deletion protection (in addition to prevent_destroy).
  deletion_protection = true

  settings {
    tier              = var.tier
    availability_type = var.ha ? "REGIONAL" : "ZONAL"
    disk_type         = "PD_SSD"
    disk_size         = var.disk_size_gb
    disk_autoresize   = true

    ip_configuration {
      # PRIVATE IP ONLY — no public IPv4, no unauthenticated networks.
      ipv4_enabled                                  = false
      private_network                               = var.private_network
      enable_private_path_for_google_cloud_services = true
      ssl_mode                                      = "ENCRYPTED_ONLY"
    }

    backup_configuration {
      enabled                        = true
      point_in_time_recovery_enabled = var.pitr
      start_time                     = "03:00"
      transaction_log_retention_days = var.pitr_log_retention_days
      backup_retention_settings {
        retained_backups = var.retained_backups
        retention_unit   = "COUNT"
      }
    }

    maintenance_window {
      day          = 7 # Sunday
      hour         = 4
      update_track = "stable"
    }

    database_flags {
      name  = "log_min_duration_statement"
      value = "1000"
    }

    # Optional CMEK is gated (see modules/kms); passed via var.cmek_key.
    insights_config {
      query_insights_enabled  = true
      record_application_tags = false
      record_client_address   = false
    }
  }

  # Optional CMEK for the instance at rest (gated; null = Google-managed).
  encryption_key_name = var.cmek_key

  lifecycle {
    prevent_destroy = true
    precondition {
      condition     = var.pg_version == "16"
      error_message = "PostgreSQL 16 is required (Decision 8)."
    }
  }
}

# Logical databases — testnet and future-mainnet are SEPARATE databases.
resource "google_sql_database" "db" {
  for_each = toset(var.databases)

  project  = var.project_id
  instance = google_sql_database_instance.pg.name
  name     = each.value
}

# Least-privilege roles are provisioned by services/signer/db_roles.sql via a
# privileged migration/admin role — NOT by Terraform and NOT from the services.
# This module only surfaces the intended role names for wiring/documentation.
# No login users with passwords are created here (passwords live in Secret
# Manager containers, injected out-of-band; see modules/secrets).
