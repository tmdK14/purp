variable "project_id" {
  description = "GCP project for the VPC and networking resources."
  type        = string
}

variable "region" {
  description = "Region for regional networking (unselected in 6A.1; env supplies)."
  type        = string
}

variable "name" {
  description = "Name prefix for network resources (usually the env name)."
  type        = string
}

variable "private_cidr" {
  description = "CIDR for the private services subnet (signer/controller/api-internal)."
  type        = string
  default     = "10.10.0.0/20"
}

variable "gateway_cidr" {
  description = "CIDR for the INDEPENDENT emergency-gateway subnet."
  type        = string
  default     = "10.20.0.0/20"
}

variable "connector_cidr" {
  description = "CIDR (/28) for the serverless VPC access connector."
  type        = string
  default     = "10.30.0.0/28"
}

variable "connector_max_instances" {
  description = "Max instances for the serverless VPC connector."
  type        = number
  default     = 3
}
