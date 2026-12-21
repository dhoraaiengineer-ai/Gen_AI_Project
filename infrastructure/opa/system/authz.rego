# Authorization for OPA's own REST API (`opa run --authorization=basic`).
#
# Policies are loaded read-only from disk at start-up. Over HTTP, callers may only check health and
# ask for decisions; nobody can upload, replace or delete policies or data, so a compromised local
# process cannot swap in an "allow everything" policy.
package system.authz

default allow := false

# Liveness / readiness probes.
allow if {
	input.method == "GET"
	input.path[0] == "health"
}

# Decision queries: POST /v1/data/auronexa/... (the backend's policy enforcement points).
allow if {
	input.method == "POST"
	input.path[0] == "v1"
	input.path[1] == "data"
	input.path[2] == "auronexa"
}
