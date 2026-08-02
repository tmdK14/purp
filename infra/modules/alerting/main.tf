# Module: alerting
# Purpose: Notification channels + alert policies (Group 21). Observability
# control plane; no stateful data -> no prevent_destroy. Channel addresses are
# operational contacts (email/pagerduty), NOT secrets; a PagerDuty/Slack token,
# if any, is provided out-of-band via the provider, never stored here.

resource "google_monitoring_notification_channel" "channel" {
  for_each = { for c in var.channels : c.display_name => c }

  project      = var.project_id
  display_name = each.value.display_name
  type         = each.value.type # "email", "pagerduty", "webhook_tokenauth", ...
  labels       = each.value.labels
  enabled      = true
}

resource "google_monitoring_alert_policy" "policy" {
  for_each = { for p in var.policies : p.display_name => p }

  project      = var.project_id
  display_name = each.value.display_name
  combiner     = "OR"

  conditions {
    display_name = each.value.condition_name
    condition_threshold {
      filter          = each.value.filter
      comparison      = each.value.comparison # e.g. "COMPARISON_GT"
      threshold_value = each.value.threshold
      duration        = each.value.duration # e.g. "300s"
      aggregations {
        alignment_period   = "60s"
        per_series_aligner = each.value.aligner # e.g. "ALIGN_RATE"
      }
      trigger {
        count = 1
      }
    }
  }

  notification_channels = [
    for name in each.value.channel_names :
    google_monitoring_notification_channel.channel[name].id
  ]

  alert_strategy {
    auto_close = "1800s"
  }

  severity = each.value.severity # "CRITICAL" | "WARNING" | "ERROR"
}
