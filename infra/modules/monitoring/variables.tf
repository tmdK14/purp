variable "project_id" {
  description = "GCP project for monitoring resources."
  type        = string
}

variable "env" {
  description = "Environment name."
  type        = string
}

variable "uptime_checks" {
  description = "Uptime checks. Signer checks MUST set internal = true (private)."
  type = list(object({
    display_name = string
    host         = string
    path         = optional(string, "/healthz")
    port         = optional(number, 443)
    internal     = optional(bool, false)
  }))
  default = []
}

variable "slo_services" {
  description = "Service ids to define SLOs for."
  type        = list(string)
  default     = []
}

variable "slos" {
  description = "Availability SLO definitions per service."
  type = list(object({
    service      = string
    goal         = number
    window_days  = number
    good_filter  = string
    total_filter = string
  }))
  default = []
}

variable "enable_dashboard" {
  description = "Create the overview dashboard."
  type        = bool
  default     = true
}
