output "uptime_check_ids" {
  description = "Map of display_name -> uptime check id."
  value       = { for k, u in google_monitoring_uptime_check_config.svc : k => u.id }
}

output "slo_ids" {
  description = "Map of service -> SLO id."
  value       = { for k, s in google_monitoring_slo.availability : k => s.name }
}

output "dashboard_id" {
  description = "Dashboard id (null if disabled)."
  value       = try(google_monitoring_dashboard.main[0].id, null)
}
