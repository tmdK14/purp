# Module: project-services
# Purpose: Enable exactly the GCP service APIs the platform needs, per project/env.
# Least-surface: only the APIs required by the composed modules are enabled.
# Not a stateful resource (enabling an API creates no billable/durable data), so
# no prevent_destroy; disable_on_destroy is false to avoid tearing shared APIs.

resource "google_project_service" "enabled" {
  for_each = toset(var.services)

  project = var.project_id
  service = each.value

  # Do not disable the API if this resource is destroyed: other tooling/projects
  # may rely on it, and re-enabling has propagation delay.
  disable_on_destroy         = false
  disable_dependent_services = false
}
