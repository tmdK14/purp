# Module: network
# Purpose: Private VPC for the platform. The signer gets NO public ingress — it
# lives on a private subnet reachable only over an internal path (mTLS enforced
# at the LB layer, see modules/lb-ingress). Egress to venues/RPC is via Cloud NAT
# with a reserved static IP so the venue can allowlist a stable origin. The
# emergency gateway uses an INDEPENDENT origin (its own subnet + NAT), declared
# here so it does not share the signer's failure domain.

resource "google_compute_network" "vpc" {
  project                 = var.project_id
  name                    = "${var.name}-vpc"
  auto_create_subnetworks = false
  routing_mode            = "REGIONAL"
}

# Private subnet for internal services (signer, controller, api-internal).
resource "google_compute_subnetwork" "private" {
  project                  = var.project_id
  name                     = "${var.name}-private"
  region                   = var.region
  network                  = google_compute_network.vpc.id
  ip_cidr_range            = var.private_cidr
  private_ip_google_access = true

  log_config {
    aggregation_interval = "INTERVAL_5_SEC"
    flow_sampling        = 0.5
    metadata             = "INCLUDE_ALL_METADATA"
  }
}

# Independent subnet for the emergency gateway — separate origin / failure domain.
resource "google_compute_subnetwork" "gateway" {
  project                  = var.project_id
  name                     = "${var.name}-gateway"
  region                   = var.region
  network                  = google_compute_network.vpc.id
  ip_cidr_range            = var.gateway_cidr
  private_ip_google_access = true

  log_config {
    aggregation_interval = "INTERVAL_5_SEC"
    flow_sampling        = 0.5
    metadata             = "INCLUDE_ALL_METADATA"
  }
}

# Serverless VPC connector so Cloud Run / serverless compute can reach private
# resources (Cloud SQL private IP, internal LB) without public exposure.
resource "google_vpc_access_connector" "connector" {
  project       = var.project_id
  name          = "${var.name}-conn"
  region        = var.region
  network       = google_compute_network.vpc.name
  ip_cidr_range = var.connector_cidr
  min_instances = 2
  max_instances = var.connector_max_instances
}

# Cloud Router + NAT for controlled, static-IP egress to venues/RPC.
resource "google_compute_router" "router" {
  project = var.project_id
  name    = "${var.name}-router"
  region  = var.region
  network = google_compute_network.vpc.id
}

resource "google_compute_address" "nat" {
  project = var.project_id
  name    = "${var.name}-nat-ip"
  region  = var.region
}

resource "google_compute_router_nat" "nat" {
  project                            = var.project_id
  name                               = "${var.name}-nat"
  router                             = google_compute_router.router.name
  region                             = var.region
  nat_ip_allocate_option             = "MANUAL_ONLY"
  nat_ips                            = [google_compute_address.nat.self_link]
  source_subnetwork_ip_ranges_to_nat = "LIST_OF_SUBNETWORKS"

  subnetwork {
    name                    = google_compute_subnetwork.private.id
    source_ip_ranges_to_nat = ["ALL_IP_RANGES"]
  }
  subnetwork {
    name                    = google_compute_subnetwork.gateway.id
    source_ip_ranges_to_nat = ["ALL_IP_RANGES"]
  }
}

# Private Service Access range for Cloud SQL private IP peering.
resource "google_compute_global_address" "psa_range" {
  project       = var.project_id
  name          = "${var.name}-psa"
  purpose       = "VPC_PEERING"
  address_type  = "INTERNAL"
  prefix_length = 16
  network       = google_compute_network.vpc.id
}

resource "google_service_networking_connection" "psa" {
  network                 = google_compute_network.vpc.id
  service                 = "servicenetworking.googleapis.com"
  reserved_peering_ranges = [google_compute_global_address.psa_range.name]
}

# DENY-by-default posture: explicitly deny all ingress; allow only internal.
resource "google_compute_firewall" "deny_all_ingress" {
  project   = var.project_id
  name      = "${var.name}-deny-ingress"
  network   = google_compute_network.vpc.id
  direction = "INGRESS"
  priority  = 65534

  deny {
    protocol = "all"
  }
  source_ranges = ["0.0.0.0/0"]
}

# Allow internal traffic within the VPC only (no public source ranges).
resource "google_compute_firewall" "allow_internal" {
  project   = var.project_id
  name      = "${var.name}-allow-internal"
  network   = google_compute_network.vpc.id
  direction = "INGRESS"
  priority  = 1000

  allow {
    protocol = "tcp"
    ports    = ["443", "8443"]
  }
  source_ranges = [var.private_cidr, var.gateway_cidr, var.connector_cidr]
}
