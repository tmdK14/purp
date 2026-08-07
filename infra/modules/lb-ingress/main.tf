# Module: lb-ingress
# Purpose: Ingress fronting for internal services. The signer is fronted by an
# INTERNAL (regional, internal-managed) load balancer with mTLS — NO public
# ingress, no external IP. The emergency gateway is given an INDEPENDENT origin
# (its own forwarding rule / IP), so it does not share the signer's ingress
# failure domain (plan6 report §12 shared-failure-domain disclosure).

# ---- Internal LB for the signer (private + mTLS) ----------------------------
resource "google_compute_region_health_check" "signer" {
  project = var.project_id
  name    = "${var.name}-signer-hc"
  region  = var.region

  https_health_check {
    port         = 8443
    request_path = "/healthz"
  }
}

resource "google_compute_region_backend_service" "signer" {
  project               = var.project_id
  name                  = "${var.name}-signer-be"
  region                = var.region
  protocol              = "HTTPS"
  load_balancing_scheme = "INTERNAL_MANAGED"
  health_checks         = [google_compute_region_health_check.signer.id]

  dynamic "backend" {
    for_each = var.signer_backends
    content {
      group = backend.value
    }
  }
}

resource "google_compute_region_url_map" "signer" {
  project         = var.project_id
  name            = "${var.name}-signer-um"
  region          = var.region
  default_service = google_compute_region_backend_service.signer.id
}

# Server-side TLS with a REQUIRED client certificate => mTLS. The client trust
# config / server cert are referenced (managed in dns-tls / Certificate Manager).
resource "google_compute_region_target_https_proxy" "signer" {
  project           = var.project_id
  name              = "${var.name}-signer-proxy"
  region            = var.region
  url_map           = google_compute_region_url_map.signer.id
  ssl_certificates  = var.signer_server_certs
  server_tls_policy = var.mtls ? var.signer_mtls_policy : null
}

# INTERNAL forwarding rule — internal IP only, no external address.
resource "google_compute_forwarding_rule" "signer" {
  project               = var.project_id
  name                  = "${var.name}-signer-fr"
  region                = var.region
  load_balancing_scheme = "INTERNAL_MANAGED"
  network               = var.network
  subnetwork            = var.private_subnet
  ip_protocol           = "TCP"
  port_range            = "8443"
  target                = google_compute_region_target_https_proxy.signer.id

  lifecycle {
    precondition {
      condition     = !var.signer_public
      error_message = "The signer must never be given public ingress."
    }
  }
}

# ---- Independent origin for the emergency gateway ---------------------------
# Separate backend + forwarding rule so the gateway is reachable even if the
# signer's ingress is degraded. The gateway is deliberately NOT part of the
# signer URL map / backend service.
resource "google_compute_region_health_check" "gateway" {
  project = var.project_id
  name    = "${var.name}-gw-hc"
  region  = var.region

  https_health_check {
    port         = 8443
    request_path = "/healthz"
  }
}

resource "google_compute_region_backend_service" "gateway" {
  project               = var.project_id
  name                  = "${var.name}-gw-be"
  region                = var.region
  protocol              = "HTTPS"
  load_balancing_scheme = "INTERNAL_MANAGED"
  health_checks         = [google_compute_region_health_check.gateway.id]

  dynamic "backend" {
    for_each = var.gateway_backends
    content {
      group = backend.value
    }
  }
}

resource "google_compute_region_url_map" "gateway" {
  project         = var.project_id
  name            = "${var.name}-gw-um"
  region          = var.region
  default_service = google_compute_region_backend_service.gateway.id
}

resource "google_compute_region_target_https_proxy" "gateway" {
  project          = var.project_id
  name             = "${var.name}-gw-proxy"
  region           = var.region
  url_map          = google_compute_region_url_map.gateway.id
  ssl_certificates = var.gateway_server_certs
}

resource "google_compute_forwarding_rule" "gateway" {
  project               = var.project_id
  name                  = "${var.name}-gw-fr"
  region                = var.region
  load_balancing_scheme = "INTERNAL_MANAGED"
  network               = var.network
  subnetwork            = var.gateway_subnet
  ip_protocol           = "TCP"
  port_range            = "8443"
  target                = google_compute_region_target_https_proxy.gateway.id
}
