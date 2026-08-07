output "platform" {
  description = "The selected hosting platform for this service."
  value       = var.platform
}

output "service_url_private" {
  description = "Private service URL / identifier (empty for non-serverless platforms)."
  value       = local.is_cloud_run ? google_cloud_run_v2_service.svc[0].uri : ""
}

output "instance_template" {
  description = "Instance template self-link for gce/confidential_vm platforms (else null)."
  value = try(
    google_compute_instance_template.cvm[0].self_link,
    try(google_compute_instance_template.gce[0].self_link, null)
  )
}
