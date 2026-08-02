variable "project_id" {
  description = "GCP project for the load-balancing resources."
  type        = string
}

variable "region" {
  description = "Region for the internal (regional) load balancers."
  type        = string
}

variable "name" {
  description = "Name prefix (usually the env name)."
  type        = string
}

variable "network" {
  description = "VPC self-link (from modules/network)."
  type        = string
}

variable "private_subnet" {
  description = "Private subnet for the signer internal forwarding rule."
  type        = string
}

variable "gateway_subnet" {
  description = "Independent subnet for the gateway forwarding rule."
  type        = string
}

variable "mtls" {
  description = "Require mutual TLS on the signer ingress."
  type        = bool
  default     = true
}

variable "signer_public" {
  description = "Guard flag: MUST remain false (signer never public)."
  type        = bool
  default     = false

  validation {
    condition     = var.signer_public == false
    error_message = "signer_public must be false; the signer has no public ingress."
  }
}

variable "signer_backends" {
  description = "Backend instance/NEG groups for the signer."
  type        = list(string)
  default     = []
}

variable "gateway_backends" {
  description = "Backend instance/NEG groups for the emergency gateway."
  type        = list(string)
  default     = []
}

variable "signer_server_certs" {
  description = "Server TLS certificate ids for the signer proxy (from dns-tls)."
  type        = list(string)
  default     = []
}

variable "gateway_server_certs" {
  description = "Server TLS certificate ids for the gateway proxy (from dns-tls)."
  type        = list(string)
  default     = []
}

variable "signer_mtls_policy" {
  description = "serverTlsPolicy id enforcing REQUIRE_CLIENT_CERT for the signer."
  type        = string
  default     = null
}
