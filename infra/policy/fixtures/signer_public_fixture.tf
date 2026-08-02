# INTENTIONALLY INSECURE fixture — must be DENIED by signer_private.rego.
module "signer" {
  source          = "../../modules/compute"
  service_name    = "purp-signer"
  private_ingress = false # <-- public: policy MUST catch this
}
