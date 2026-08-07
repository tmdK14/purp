variable "project_id" {
  description = "GCP project in which to enable service APIs."
  type        = string
}

variable "services" {
  description = "List of service API identifiers to enable (least-surface)."
  type        = list(string)
  # Reviewable default: the APIs the composed modules require. Envs may trim.
  default = [
    "compute.googleapis.com",
    "run.googleapis.com",
    "container.googleapis.com",
    "sqladmin.googleapis.com",
    "servicenetworking.googleapis.com",
    "vpcaccess.googleapis.com",
    "cloudkms.googleapis.com",
    "secretmanager.googleapis.com",
    "iam.googleapis.com",
    "iamcredentials.googleapis.com",
    "dns.googleapis.com",
    "certificatemanager.googleapis.com",
    "monitoring.googleapis.com",
    "logging.googleapis.com",
    "cloudbilling.googleapis.com",
    "billingbudgets.googleapis.com",
    "storage.googleapis.com",
    "artifactregistry.googleapis.com",
  ]
}
