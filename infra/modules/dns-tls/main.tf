# Module: dns-tls
# Purpose: Managed DNS zone (Cloud DNS) + managed TLS certificates (Certificate
# Manager) for internal service hostnames, plus the mTLS trust config used by the
# signer's internal LB. Public app/marketing hostnames are handled by Cloudflare
# (see modules/cloudflare); this module owns GCP-side DNS/TLS for private origins.

resource "google_dns_managed_zone" "zone" {
  project     = var.project_id
  name        = var.zone_name
  dns_name    = var.dns_name # e.g. "internal.purp.win."
  description = "Managed zone for ${var.env} internal service hostnames."
  visibility  = var.visibility # "private" for internal origins

  dynamic "private_visibility_config" {
    for_each = var.visibility == "private" ? [1] : []
    content {
      networks {
        network_url = var.network
      }
    }
  }
}

# Managed TLS certificate for internal hostnames (server side).
resource "google_certificate_manager_certificate" "server" {
  for_each = { for c in var.certificates : c.name => c }

  project     = var.project_id
  name        = each.value.name
  scope       = "ALL_REGIONS"
  description = "Server TLS cert for ${each.value.name}"

  managed {
    domains = each.value.domains
  }
}

# Trust config carrying the client CA bundle for signer mTLS. The CA material is
# supplied out-of-band as a reference (no private keys in this module).
resource "google_certificate_manager_trust_config" "mtls" {
  count       = var.enable_mtls_trust ? 1 : 0
  project     = var.project_id
  name        = "${var.env}-signer-mtls-trust"
  location    = var.region
  description = "Client CA trust anchors for signer mTLS."

  dynamic "trust_stores" {
    for_each = var.trust_anchor_pems
    content {
      trust_anchors {
        pem_certificate = trust_stores.value # public CA cert PEM only, never a key
      }
    }
  }
}

# A/AAAA records for internal origins (populated from LB internal IPs at compose).
resource "google_dns_record_set" "a" {
  for_each = var.a_records

  project      = var.project_id
  managed_zone = google_dns_managed_zone.zone.name
  name         = each.key
  type         = "A"
  ttl          = 300
  rrdatas      = each.value
}
