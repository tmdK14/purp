# Policy: no secret values / plaintext secrets in Terraform, tfvars, or state.
# Forbids secret-version resources and any `secret_data`/plaintext attribute.
# Target: conftest hcl2 parser over infra/**/*.tf.
package main

import rego.v1

# Forbid the secret-version resource entirely (values must be injected out-of-band).
deny contains msg if {
	some name
	input.resource.google_secret_manager_secret_version[name]
	msg := sprintf("google_secret_manager_secret_version.%s is forbidden: secret values must never be in Terraform", [name])
}

# Forbid a `secret_data` argument on any resource.
deny contains msg if {
	some kind
	some name
	body := input.resource[kind][name]
	object.get(body, "secret_data", null) != null
	msg := sprintf("%s.%s sets secret_data (forbidden: no secret values in Terraform)", [kind, name])
}

# Forbid obvious plaintext-secret attribute names on any resource.
_forbidden_attrs := {"secret_data", "private_key", "private_key_pem", "password", "plaintext"}

deny contains msg if {
	some kind
	some name
	body := input.resource[kind][name]
	some attr in _forbidden_attrs
	val := object.get(body, attr, null)
	val != null
	not _is_reference(val)
	msg := sprintf("%s.%s sets literal %q (use a Secret Manager reference / out-of-band injection)", [kind, name, attr])
}

# Forbid a secret-looking default on a variable (catches embedded values in vars).
deny contains msg if {
	some vname
	v := input.variable[vname]
	regex.match(`(?i)(secret_data|private_key|password|plaintext)`, vname)
	d := object.get(v, "default", null)
	is_string(d)
	d != ""
	msg := sprintf("variable %q has a literal default value (no secret values in Terraform)", [vname])
}

# A value is a reference (interpolation) rather than a literal secret.
_is_reference(val) if {
	is_string(val)
	contains(val, "${")
}
