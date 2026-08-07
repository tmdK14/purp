# Policy: mainnet must be disabled by default. Any variable named
# `mainnet_enabled` must default to false; a `future-mainnet-enabled` env dir is
# forbidden in 6A.
# Target: conftest hcl2 parser over infra/**/*.tf.
package main

import rego.v1

# The mainnet_enabled variable (when present) must default to false.
deny contains msg if {
	v := input.variable.mainnet_enabled
	object.get(v, "default", true) != false
	msg := "variable mainnet_enabled must default to false in 6A"
}

# No resource may unconditionally enable a mainnet path via a literal true flag.
deny contains msg if {
	some kind
	some name
	body := input.resource[kind][name]
	object.get(body, "mainnet_enabled", false) == true
	msg := sprintf("resource %s.%s hardcodes mainnet_enabled = true (forbidden in 6A)", [kind, name])
}
