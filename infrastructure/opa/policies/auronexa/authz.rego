# Auronexa GovernAI — authorization policy (the policy decision point, ADR-043).
#
# The backend's policy enforcement points (route guards and the tool registry) build `input`
# from server-verified facts only — never from browser-supplied fields:
#
#   {
#     "subject":  {"user_id": "<app user id>", "roles": ["risk_manager"], "tenant_id": "<uuid>"},
#     "tenant":   {"id": "<uuid>", "status": "active"},          # request PEP (membership-verified)
#     "action":   "risk:analyze",                                 # a permission in data.json
#     "resource": {"type": "tool", "id": "calculate_var", "tenant_id": "<uuid> | null"},
#     "agent":    {"key": "risk"}                                 # when an agent acts
#   }
#
# Default deny. `decision` returns allow, every deny reason and the policy version, so each
# decision can be audited and traced to the policy that made it. Role → permission data lives in
# data.json (same directory → data.auronexa); the backend reads the same file for display only.
package auronexa.authz

default allow := false

policy_version := data.auronexa.policy_version

allow if {
	permitted
	count(deny) == 0
}

decision := {
	"allow": allow,
	"reasons": sort([r | some r in deny]),
	"policy_version": policy_version,
}

# ------------------------------------------------------------------ role grants (RBAC)

permitted if {
	some role in input.subject.roles
	input.action in data.auronexa.roles[role].permissions
}

# ------------------------------------------------------------------ input validity
# null, "" and non-strings are all "missing": in Rego `not x` only catches undefined/false, so a
# null tenant would otherwise slip past the missing-tenant check (caught by the parity test).

has_tenant if {
	is_string(input.subject.tenant_id)
	input.subject.tenant_id != ""
}

has_action if {
	is_string(input.action)
	input.action != ""
}

# ------------------------------------------------------------------ deny reasons

deny contains "missing tenant context" if not has_tenant

deny contains "missing action" if not has_action

deny contains "unknown action" if {
	has_action
	not data.auronexa.permissions[input.action]
}

deny contains msg if {
	data.auronexa.permissions[input.action]
	not permitted
	msg := sprintf("no role of the caller grants %s", [input.action])
}

# The request PEP sends the membership-verified tenant; it must match the subject and be active.
deny contains "tenant context mismatch" if {
	input.tenant
	input.tenant.id != input.subject.tenant_id
}

deny contains "tenant is not active" if {
	input.tenant
	not input.tenant.status == "active"
}

# A tenant-owned resource must belong to the caller's tenant. Platform resources have a null
# tenant and are governed by the action's permission alone.
deny contains "resource belongs to another tenant" if {
	input.resource.tenant_id != null
	input.resource.tenant_id != input.subject.tenant_id
}

# ------------------------------------------------------------------ documents (ABAC)
# Any action on a document (upload, delete, read) also needs the permission its classification
# requires: nobody may write, delete or assign a classification they are not cleared to read.

role_grants(permission) if {
	some role in input.subject.roles
	permission in data.auronexa.roles[role].permissions
}

deny contains "unknown document classification" if {
	input.resource.type == "document"
	not data.auronexa.classifications[input.resource.classification]
}

deny contains msg if {
	input.resource.type == "document"
	required := data.auronexa.classifications[input.resource.classification].requires
	required != null
	not role_grants(required)
	msg := sprintf("classification %s requires %s", [input.resource.classification, required])
}
