# INTENTIONALLY INSECURE fixture — must be DENIED by mainnet_disabled_default.rego.
variable "mainnet_enabled" {
  type    = bool
  default = true # <-- mainnet on by default: policy MUST catch this
}
