# Module: monitoring
# Purpose: Uptime checks + SLO definitions + a dashboard for the platform
# (Group 17). Read-only observability; no stateful data, so no prevent_destroy.
# The signer is checked via an INTERNAL uptime check (private) — never a public
# probe (the signer has no public endpoint).

resource "google_monitoring_uptime_check_config" "svc" {
  for_each = { for u in var.uptime_checks : u.display_name => u }

  project      = var.project_id
  display_name = each.value.display_name
  timeout      = "10s"
  period       = "60s"

  http_check {
    path         = each.value.path
    port         = each.value.port
    use_ssl      = true
    validate_ssl = true
  }

  monitored_resource {
    type = "uptime_url"
    labels = {
      project_id = var.project_id
      host       = each.value.host
    }
  }

  # Private origins (e.g. the signer) are probed from inside the VPC, never from
  # public static checkers.
  checker_type = each.value.internal ? "VPC_CHECKERS" : "STATIC_IP_CHECKERS"
}

# SLO service + availability SLO per monitored service.
resource "google_monitoring_custom_service" "svc" {
  for_each     = toset(var.slo_services)
  project      = var.project_id
  service_id   = each.value
  display_name = each.value
}

resource "google_monitoring_slo" "availability" {
  for_each = { for s in var.slos : s.service => s }

  project             = var.project_id
  service             = google_monitoring_custom_service.svc[each.value.service].service_id
  slo_id              = "${each.value.service}-availability"
  display_name        = "${each.value.service} availability"
  goal                = each.value.goal            # e.g. 0.995
  rolling_period_days = each.value.window_days     # e.g. 30

  request_based_sli {
    good_total_ratio {
      good_service_filter  = each.value.good_filter
      total_service_filter = each.value.total_filter
    }
  }
}

resource "google_monitoring_dashboard" "main" {
  count          = var.enable_dashboard ? 1 : 0
  project        = var.project_id
  dashboard_json = jsonencode({
    displayName = "${var.env} platform overview"
    gridLayout  = { columns = 2, widgets = [] }
  })
}
