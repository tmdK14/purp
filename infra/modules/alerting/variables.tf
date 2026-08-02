variable "project_id" {
  description = "GCP project for alerting resources."
  type        = string
}

variable "channels" {
  description = "Notification channels. labels hold contact addresses, NOT secrets."
  type = list(object({
    display_name = string
    type         = string
    labels       = map(string)
  }))
  default = []
}

variable "policies" {
  description = "Alert policies referencing channels by display_name."
  type = list(object({
    display_name   = string
    condition_name = string
    filter         = string
    comparison     = string
    threshold      = number
    duration       = string
    aligner        = string
    severity       = optional(string, "WARNING")
    channel_names  = list(string)
  }))
  default = []
}
