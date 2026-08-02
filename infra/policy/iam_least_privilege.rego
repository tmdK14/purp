# Policy: least-privilege IAM. No roles/owner, no roles/editor, no wildcard
# members or roles anywhere IAM is granted (project/kms/secret/SA bindings).
# Target: conftest hcl2 parser over infra/**/*.tf.
package main

import rego.v1

_iam_kinds := {
	"google_project_iam_member",
	"google_project_iam_binding",
	"google_kms_crypto_key_iam_member",
	"google_secret_manager_secret_iam_member",
	"google_service_account_iam_member",
	"google_storage_bucket_iam_member",
}

_resources(kind) := [[name, body] |
	some name
	body := input.resource[kind][name]
]

# Forbid owner/editor roles.
deny contains msg if {
	some kind in _iam_kinds
	some [name, body] in _resources(kind)
	role := object.get(body, "role", "")
	role in {"roles/owner", "roles/editor"}
	msg := sprintf("%s %q uses forbidden role %q (least privilege)", [kind, name, role])
}

# Forbid wildcard roles.
deny contains msg if {
	some kind in _iam_kinds
	some [name, body] in _resources(kind)
	role := object.get(body, "role", "")
	contains(role, "*")
	msg := sprintf("%s %q uses a wildcard role %q", [kind, name, role])
}

# Forbid wildcard members.
deny contains msg if {
	some kind in _iam_kinds
	some [name, body] in _resources(kind)
	member := object.get(body, "member", "")
	_is_wildcard_member(member)
	msg := sprintf("%s %q grants to a wildcard member %q", [kind, name, member])
}

# Guard the iam module's default variable too (bindings list).
deny contains msg if {
	b := input.variable.bindings["default"][_]
	b.role in {"roles/owner", "roles/editor"}
	msg := sprintf("iam bindings default includes forbidden role %q", [b.role])
}

_is_wildcard_member(m) if m == "allUsers"

_is_wildcard_member(m) if m == "allAuthenticatedUsers"

_is_wildcard_member(m) if contains(m, "allUsers")

_is_wildcard_member(m) if contains(m, "allAuthenticatedUsers")
