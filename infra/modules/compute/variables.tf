variable "platform" {
  description = "Hosting platform (NOT pre-selected): cloud_run|gke|gce|confidential_vm."
  type        = string
  default     = "cloud_run"

  validation {
    condition     = contains(["cloud_run", "gke", "gce", "confidential_vm"], var.platform)
    error_message = "platform must be one of cloud_run, gke, gce, confidential_vm."
  }
}

variable "project_id" {
  description = "GCP project for the compute resource."
  type        = string
}

variable "region" {
  description = "Region/location (unselected in 6A.1; env supplies)."
  type        = string
}

variable "service_name" {
  description = "Logical service name (signer/controller/gateway/api-internal)."
  type        = string
}

variable "image" {
  description = "Container image ref (cloud_run/gke) or boot image (gce/cvm)."
  type        = string
}

variable "service_account_email" {
  description = "Runtime service account email (workload identity; no exported keys)."
  type        = string
}

variable "private_ingress" {
  description = "If true, no public ingress (REQUIRED true for the signer)."
  type        = bool
  default     = true
}

variable "mtls" {
  description = "Require mutual TLS at the ingress path (LB enforces; see lb-ingress)."
  type        = bool
  default     = true
}

variable "egress_static" {
  description = "Route egress through the NAT static IP (venue allowlisting)."
  type        = bool
  default     = true
}

variable "min_instances" {
  description = "Minimum instances (>=1 for background-loop services; no scale-to-zero)."
  type        = number
  default     = 1
}

variable "max_instances" {
  description = "Maximum instances."
  type        = number
  default     = 2
}

variable "cpu" {
  description = "CPU limit for serverless containers."
  type        = string
  default     = "1"
}

variable "memory" {
  description = "Memory limit for serverless containers."
  type        = string
  default     = "512Mi"
}

variable "vpc_connector" {
  description = "Serverless VPC access connector id (cloud_run)."
  type        = string
  default     = null
}

variable "subnetwork" {
  description = "Private subnetwork self-link (gce/confidential_vm; no public IP)."
  type        = string
  default     = null
}

variable "gke_cluster" {
  description = "Existing GKE cluster name (gke platform)."
  type        = string
  default     = null
}

variable "gce_machine_type" {
  description = "Machine type for gce/gke node pool."
  type        = string
  default     = "e2-standard-2"
}

variable "confidential_machine_type" {
  description = "Confidential VM machine type (SEV-capable)."
  type        = string
  default     = "n2d-standard-2"
}

variable "cmek_key" {
  description = "Optional CMEK key self-link for disks (GATED; null = Google-managed)."
  type        = string
  default     = null
}

variable "env_plain" {
  description = "NON-secret environment config (never secret values)."
  type        = map(string)
  default     = {}
}

variable "secret_env" {
  description = "Map of ENV_NAME -> Secret Manager secret id (value injected at runtime)."
  type        = map(string)
  default     = {}
}
