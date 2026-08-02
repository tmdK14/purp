variable "billing_account" {
  description = "Billing account id (human-owned; BLOCKED_REQUIRED until provided)."
  type        = string
}

variable "project_number" {
  description = "GCP project number the budget filters on."
  type        = string
}

variable "display_name" {
  description = "Budget display name."
  type        = string
  default     = "purp-testnet-staging"
}

variable "currency" {
  description = "Budget currency code."
  type        = string
  default     = "USD"
}

variable "monthly_amount" {
  description = "Monthly budget amount (whole currency units). See cost-model.md."
  type        = number
  default     = 300
}

variable "thresholds" {
  description = "Threshold percentages (current spend) that fire alerts."
  type        = list(number)
  default     = [0.5, 0.8, 0.9, 1.0]
}

variable "notification_channels" {
  description = "Monitoring notification channel ids for budget alerts."
  type        = list(string)
  default     = []
}
