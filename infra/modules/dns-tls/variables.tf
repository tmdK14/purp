variable "project_id" {
  description = "GCP project for DNS/TLS resources."
  type        = string
}

variable "region" {
  description = "Region for regional Certificate Manager resources."
  type        = string
}

variable "env" {
  description = "Environment name."
  type        = string
}

variable "zone_name" {
  description = "Cloud DNS managed zone resource name."
  type        = string
}

variable "dns_name" {
  description = "Zone DNS name (trailing dot), e.g. internal.purp.win."
  type        = string
}

variable "visibility" {
  description = "Zone visibility: private (internal origins) or public."
  type        = string
  default     = "private"
}

variable "network" {
  description = "VPC self-link for private-zone visibility."
  type        = string
  default     = null
}

variable "certificates" {
  description = "Managed server TLS certificates to create."
  type = list(object({
    name    = string
    domains = list(string)
  }))
  default = []
}

variable "enable_mtls_trust" {
  description = "Create the trust config for signer mTLS client certs."
  type        = bool
  default     = true
}

variable "trust_anchor_pems" {
  description = "Client CA anchor PEMs (PUBLIC certs only; never private keys)."
  type        = list(string)
  default     = []
}

variable "a_records" {
  description = "Map of FQDN -> list of A-record IPs (internal LB IPs)."
  type        = map(list(string))
  default     = {}
}
