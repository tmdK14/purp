# Policy: every durable/stateful resource must declare
# lifecycle { prevent_destroy = true }.
# Target: conftest hcl2 parser over infra/**/*.tf.
package main

import rego.v1

# Resource types considered stateful/durable in this design.
_stateful := {
	"google_storage_bucket",                 # tf state, log/backup exports
	"google_kms_key_ring",
	"google_kms_crypto_key",
	"google_sql_database_instance",
	"google_logging_project_bucket_config",
	"google_backup_dr_backup_vault",
}

_resources(kind) := [[name, body] |
	some name
	body := input.resource[kind][name]
]

deny contains msg if {
	some kind in _stateful
	some [name, body] in _resources(kind)
	not _has_prevent_destroy(body)
	msg := sprintf("stateful resource %s.%s must set lifecycle { prevent_destroy = true }", [kind, name])
}

_has_prevent_destroy(body) if {
	lc := object.get(body, "lifecycle", [])
	some l in _as_array(lc)
	l.prevent_destroy == true
}

_as_array(x) := x if is_array(x)

_as_array(x) := [x] if not is_array(x)
