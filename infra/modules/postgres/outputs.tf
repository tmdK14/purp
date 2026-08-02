output "instance" {
  description = "Cloud SQL instance name."
  value       = google_sql_database_instance.pg.name
}

output "connection_name" {
  description = "Instance connection name (PROJECT:REGION:INSTANCE) for the proxy."
  value       = google_sql_database_instance.pg.connection_name
}

output "private_ip" {
  description = "Private IP address of the instance (no public IP is created)."
  value       = google_sql_database_instance.pg.private_ip_address
}

output "databases" {
  description = "Logical databases created on the instance."
  value       = [for d in google_sql_database.db : d.name]
}

output "roles" {
  description = "Intended least-privilege role names (provisioned via db_roles.sql)."
  value       = var.role_names
}
