variable "account_id" {
  description = "Cloudflare account id."
  type        = string
}

variable "zone_id" {
  description = "Cloudflare DNS zone id for purp.win."
  type        = string
}

variable "app_project_name" {
  description = "Pages project for the agent app (matches wrangler.toml)."
  type        = string
  default     = "purp-app"
}

variable "web_project_name" {
  description = "Pages project for the marketing/market-data site."
  type        = string
  default     = "purp-win"
}

variable "production_branch" {
  description = "Git branch mapped to production deployments."
  type        = string
  default     = "main"
}

variable "compatibility_date" {
  description = "Workers/Pages compatibility date (matches wrangler.toml)."
  type        = string
  default     = "2024-09-23"
}

variable "app_hostname" {
  description = "Custom domain for the app project (e.g. app.purp.win); null to skip."
  type        = string
  default     = null
}

variable "web_hostname" {
  description = "Custom domain for the web project; null to skip."
  type        = string
  default     = null
}

variable "app_plain_vars" {
  description = "NON-secret production env vars for the app project."
  type        = map(string)
  default     = {}
}

variable "web_plain_vars" {
  description = "NON-secret production env vars for the web project."
  type        = map(string)
  default     = {}
}
