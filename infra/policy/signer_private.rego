# Policy: the signer must have NO public ingress (private + mTLS only).
# Also guards the signer_public escape hatch and external LB schemes.
# Target: conftest hcl2 parser over infra/**/*.tf.
package main

import rego.v1

# Helper: iterate resources of a given type as [name, body] pairs.
_resources(kind) := [[name, body] |
	some name
	body := input.resource[kind][name]
]

# Deny a Cloud Run service that looks like the signer but is not INTERNAL ingress.
deny contains msg if {
	some [name, body] in _resources("google_cloud_run_v2_service")
	_is_signer(name, body)
	body.ingress != "INGRESS_TRAFFIC_INTERNAL_ONLY"
	msg := sprintf("signer Cloud Run service %q must set ingress = "INGRESS_TRAFFIC_INTERNAL_ONLY" (no public ingress)", [name])
}

# Deny any external load-balancing scheme on a signer-related backend/forwarding rule.
deny contains msg if {
	some kind in {"google_compute_forwarding_rule", "google_compute_region_backend_service", "google_compute_backend_service"}
	some [name, body] in _resources(kind)
	_is_signer(name, body)
	startswith(object.get(body, "load_balancing_scheme", ""), "EXTERNAL")
	msg := sprintf("signer resource %q must not use an EXTERNAL load_balancing_scheme", [name])
}

# Deny the explicit escape hatch being flipped on.
deny contains msg if {
	some [name, body] in _resources("google_compute_forwarding_rule")
	object.get(body, "signer_public", false) == true
	msg := sprintf("signer_public must remain false on %q", [name])
}

# Deny a GCE/Confidential-VM signer instance template that assigns a public IP.
deny contains msg if {
	some kind in {"google_compute_instance_template", "google_compute_instance"}
	some [name, body] in _resources(kind)
	_is_signer(name, body)
	_has_access_config(body)
	msg := sprintf("signer instance %q must not have a public access_config (external IP)", [name])
}

_is_signer(name, body) if contains(lower(name), "signer")

_is_signer(_, body) if contains(lower(object.get(body, "service_name", "")), "signer")

_has_access_config(body) if {
	ni := object.get(body, "network_interface", [])
	some n in _as_array(ni)
	object.get(n, "access_config", null) != null
}

_as_array(x) := x if is_array(x)

_as_array(x) := [x] if not is_array(x)

# Module-level guard (Plan 6A.1 security-review Low fix): a compute module
# composed as the signer must set private_ingress = true. Resource-level rules
# above are inert for the generic compute module (interpolated service_name), so
# this inspects the module CALL where service_name/name are literals.
deny contains msg if {
	some name, body in input.module
	_module_is_signer(name, body)
	object.get(body, "private_ingress", true) != true
	msg := sprintf("signer compute module %q must set private_ingress = true (no public ingress)", [name])
}

_module_is_signer(name, _) if contains(lower(name), "signer")

_module_is_signer(_, body) if contains(lower(object.get(body, "service_name", "")), "signer")
