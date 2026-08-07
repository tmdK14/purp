# Policy: module sources must be LOCAL and pinned. No remote/unpinned refs. If a
# remote source is ever introduced it must be pinned to an exact ?ref=<tag> AND a
# commit SHA. Local sources (./ or ../) are the only allowed form in 6A.
# Target: conftest hcl2 parser over infra/**/*.tf.
package main

import rego.v1

_modules := [[name, body] |
	some name
	body := input.module[name]
]

# Deny non-local module sources unless pinned to an exact 40-char commit SHA.
deny contains msg if {
	some [name, body] in _modules
	src := object.get(body, "source", "")
	not _is_local(src)
	not _is_sha_pinned(src)
	msg := sprintf("module %q source %q must be local (../ or ./) or pinned to an exact commit SHA", [name, src])
}

# Deny registry-style sources (e.g. "namespace/name/provider") outright in 6A.
deny contains msg if {
	some [name, body] in _modules
	src := object.get(body, "source", "")
	not _is_local(src)
	not contains(src, "?ref=")
	not contains(src, "://")
	msg := sprintf("module %q uses a registry/floating source %q (LOCAL modules only in 6A)", [name, src])
}

_is_local(src) if startswith(src, "../")

_is_local(src) if startswith(src, "./")

# Accept only if it carries a ?ref= that looks like a full 40-hex commit SHA.
_is_sha_pinned(src) if {
	contains(src, "?ref=")
	regex.match(`\?ref=[0-9a-f]{40}`, src)
}
