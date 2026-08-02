output "enabled_services" {
  description = "The set of service APIs enabled by this module."
  value       = [for s in google_project_service.enabled : s.service]
}
