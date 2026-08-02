output "bucket_id" {
  description = "Durable audit log bucket id."
  value       = google_logging_project_bucket_config.audit.id
}

output "sink_name" {
  description = "Logging sink name."
  value       = google_logging_project_sink.sink.name
}

output "writer_identity" {
  description = "Least-privilege writer identity for the sink (grant on destination)."
  value       = google_logging_project_sink.sink.writer_identity
}
