# Module: compute
# Purpose: Host a service (signer / controller / gateway / api-internal) on a
# platform that is NOT pre-selected (plan6 report §9, Correction 3). The
# `platform` variable selects among candidates: cloud_run | gke | gce |
# confidential_vm. Exactly one implementation is instantiated via count guards.
#
# The signer MUST be private (private_ingress = true) with mTLS; scale-to-zero is
# disabled for background-loop services. No credential is embedded; workload
# identity + Secret Manager references are wired by the env. CMEK is gated.
#
# This module intentionally keeps each platform block minimal-but-reviewable; the
# final platform is chosen by a named human owner at the 6A.2 gate.

locals {
  is_cloud_run       = var.platform == "cloud_run"
  is_gke             = var.platform == "gke"
  is_gce             = var.platform == "gce"
  is_confidential_vm = var.platform == "confidential_vm"
  # Private services must never get default (public) ingress. Cloud Run v2 uses
  # the INGRESS_TRAFFIC_* enum.
  run_ingress = var.private_ingress ? "INGRESS_TRAFFIC_INTERNAL_ONLY" : "INGRESS_TRAFFIC_INTERNAL_LOAD_BALANCER"
}

# ---- Candidate: Cloud Run (serverless) --------------------------------------
resource "google_cloud_run_v2_service" "svc" {
  count    = local.is_cloud_run ? 1 : 0
  project  = var.project_id
  name     = var.service_name
  location = var.region
  ingress  = local.run_ingress

  template {
    service_account = var.service_account_email

    # No scale-to-zero for background-loop services (min_instances >= 1).
    scaling {
      min_instance_count = var.min_instances
      max_instance_count = var.max_instances
    }

    vpc_access {
      connector = var.vpc_connector
      egress    = "ALL_TRAFFIC" # via NAT static IP for venue allowlisting
    }

    containers {
      image = var.image

      # CPU always allocated (background loops run outside requests).
      resources {
        cpu_idle = false
        limits   = { cpu = var.cpu, memory = var.memory }
      }

      dynamic "env" {
        for_each = var.env_plain
        content {
          name  = env.key
          value = env.value # NON-secret config only; secrets via secret refs below
        }
      }

      # Secret Manager references (values injected at runtime, never in state).
      dynamic "env" {
        for_each = var.secret_env
        content {
          name = env.key
          value_source {
            secret_key_ref {
              secret  = env.value
              version = "latest"
            }
          }
        }
      }
    }
  }
}

# ---- Candidate: GKE node pool (workload-identity enabled cluster assumed) ----
resource "google_container_node_pool" "pool" {
  count      = local.is_gke ? 1 : 0
  project    = var.project_id
  name       = "${var.service_name}-pool"
  location   = var.region
  cluster    = var.gke_cluster
  node_count = var.min_instances

  node_config {
    machine_type    = var.gce_machine_type
    service_account = var.service_account_email
    oauth_scopes    = ["https://www.googleapis.com/auth/cloud-platform"]
    workload_metadata_config {
      mode = "GKE_METADATA" # workload identity, no node-level keys
    }
    shielded_instance_config {
      enable_secure_boot          = true
      enable_integrity_monitoring = true
    }
  }
}

# ---- Candidate: GCE managed instance (private, shielded) ---------------------
resource "google_compute_instance_template" "gce" {
  count        = local.is_gce ? 1 : 0
  project      = var.project_id
  name_prefix  = "${var.service_name}-"
  machine_type = var.gce_machine_type

  disk {
    source_image = var.image # a boot image ref, not a container tag, for GCE
    auto_delete  = true
    boot         = true
    disk_encryption_key {
      kms_key_self_link = var.cmek_key # gated; null = Google-managed
    }
  }

  network_interface {
    subnetwork = var.subnetwork
    # No access_config block => NO public/external IP.
  }

  service_account {
    email  = var.service_account_email
    scopes = ["cloud-platform"]
  }

  shielded_instance_config {
    enable_secure_boot          = true
    enable_vtpm                 = true
    enable_integrity_monitoring = true
  }

  lifecycle {
    create_before_destroy = true
  }
}

# ---- Candidate: Confidential VM (raw-key memory isolation for the signer) ----
resource "google_compute_instance_template" "cvm" {
  count        = local.is_confidential_vm ? 1 : 0
  project      = var.project_id
  name_prefix  = "${var.service_name}-cvm-"
  machine_type = var.confidential_machine_type

  confidential_instance_config {
    enable_confidential_compute = true
    confidential_instance_type  = "SEV"
  }

  scheduling {
    on_host_maintenance = "TERMINATE" # required for confidential compute
  }

  disk {
    source_image = var.image
    auto_delete  = true
    boot         = true
    disk_encryption_key {
      kms_key_self_link = var.cmek_key
    }
  }

  network_interface {
    subnetwork = var.subnetwork
    # No access_config => NO public IP (private + mTLS only).
  }

  service_account {
    email  = var.service_account_email
    scopes = ["cloud-platform"]
  }

  shielded_instance_config {
    enable_secure_boot          = true
    enable_vtpm                 = true
    enable_integrity_monitoring = true
  }

  lifecycle {
    create_before_destroy = true
  }
}
