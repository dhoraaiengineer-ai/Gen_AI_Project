package auronexa.authz_test

import data.auronexa.authz

nw := "0b6d0f0e-7a3c-4d7e-9a51-2f9c6d0e1a01"

ct := "0b6d0f0e-7a3c-4d7e-9a51-2f9c6d0e1a02"

base(role, action) := {
	"subject": {"user_id": "u-1", "roles": [role], "tenant_id": nw},
	"tenant": {"id": nw, "status": "active"},
	"action": action,
}

# ------------------------------------------------------------------ allows

test_analyst_may_run_agents if {
	authz.allow with input as base("analyst", "agents:run")
}

test_risk_manager_may_analyze_risk if {
	authz.allow with input as base("risk_manager", "risk:analyze")
}

test_compliance_may_decide_approvals if {
	authz.allow with input as base("compliance_officer", "approvals:decide")
}

test_platform_resource_with_null_tenant_is_allowed if {
	inp := object.union(base("analyst", "agents:run"), {"resource": {"type": "agent", "id": "market", "tenant_id": null}})
	authz.allow with input as inp
}

test_tool_pep_without_tenant_object_is_allowed if {
	inp := object.remove(base("risk_manager", "risk:analyze"), ["tenant"])
	authz.allow with input as inp
}

# ------------------------------------------------------------------ default deny

test_empty_input_is_denied if {
	not authz.allow with input as {}
}

test_viewer_may_not_run_agents if {
	not authz.allow with input as base("viewer", "agents:run")
}

test_admin_may_not_approve_segregation_of_duties if {
	not authz.allow with input as base("admin", "approvals:decide")
}

test_unknown_action_is_denied if {
	not authz.allow with input as base("admin", "documents:read")
	"unknown action" in authz.decision.reasons with input as base("admin", "documents:read")
}

test_unknown_role_is_denied if {
	not authz.allow with input as base("superuser", "agents:run")
}

test_missing_tenant_is_denied if {
	inp := {"subject": {"user_id": "u-1", "roles": ["analyst"]}, "action": "agents:run"}
	not authz.allow with input as inp
	"missing tenant context" in authz.decision.reasons with input as inp
}

test_null_tenant_is_denied if {
	inp := {"subject": {"user_id": "u-1", "roles": ["analyst"], "tenant_id": null}, "action": "agents:run"}
	not authz.allow with input as inp
	"missing tenant context" in authz.decision.reasons with input as inp
}

test_empty_tenant_is_denied if {
	inp := {"subject": {"user_id": "u-1", "roles": ["analyst"], "tenant_id": ""}, "action": "agents:run"}
	not authz.allow with input as inp
}

test_non_string_tenant_is_denied if {
	inp := {"subject": {"user_id": "u-1", "roles": ["analyst"], "tenant_id": true}, "action": "agents:run"}
	not authz.allow with input as inp
}

test_empty_action_is_missing_not_unknown if {
	d := authz.decision with input as base("admin", "")
	d.allow == false
	d.reasons == ["missing action"]
}

test_tenant_mismatch_is_denied if {
	inp := object.union(base("analyst", "agents:run"), {"tenant": {"id": ct, "status": "active"}})
	not authz.allow with input as inp
}

test_suspended_tenant_is_denied if {
	inp := object.union(base("analyst", "agents:run"), {"tenant": {"id": nw, "status": "suspended"}})
	not authz.allow with input as inp
	"tenant is not active" in authz.decision.reasons with input as inp
}

test_tenant_without_status_is_denied if {
	inp := object.union(object.remove(base("analyst", "agents:run"), ["tenant"]), {"tenant": {"id": nw}})
	not authz.allow with input as inp
}

test_cross_tenant_resource_is_denied if {
	inp := object.union(base("risk_manager", "risk:analyze"), {"resource": {"type": "portfolio", "id": "PF-A", "tenant_id": ct}})
	not authz.allow with input as inp
	"resource belongs to another tenant" in authz.decision.reasons with input as inp
}

test_privileged_looking_claims_grant_nothing if {
	inp := object.union(base("viewer", "admin:manage"), {"claims": {"realm_access": {"roles": ["admin"]}}})
	not authz.allow with input as inp
}

# ------------------------------------------------------------------ documents (ABAC)

doc(role, classification) := object.union(
	base(role, "documents:write"),
	{"resource": {"type": "document", "id": "d-1", "tenant_id": nw, "classification": classification}},
)

test_analyst_may_write_internal_documents if {
	authz.allow with input as doc("analyst", "internal")
}

test_analyst_may_not_write_confidential_documents if {
	not authz.allow with input as doc("analyst", "confidential")
	"classification confidential requires documents:read_restricted" in authz.decision.reasons with input as doc("analyst", "confidential")
}

test_analyst_may_not_write_restricted_documents if {
	not authz.allow with input as doc("analyst", "restricted")
}

test_compliance_may_write_confidential_documents if {
	authz.allow with input as doc("compliance_officer", "confidential")
}

test_unknown_classification_is_denied if {
	not authz.allow with input as doc("compliance_officer", "top-secret")
	"unknown document classification" in authz.decision.reasons with input as doc("compliance_officer", "top-secret")
}

test_document_of_another_tenant_is_denied if {
	inp := object.union(doc("compliance_officer", "internal"), {"resource": {"tenant_id": ct}})
	not authz.allow with input as inp
}

# ------------------------------------------------------------------ decision shape

test_decision_carries_policy_version_and_reasons if {
	d := authz.decision with input as base("viewer", "agents:run")
	d.allow == false
	d.policy_version == data.auronexa.policy_version
	count(d.reasons) > 0
}

test_allowed_decision_has_no_reasons if {
	d := authz.decision with input as base("analyst", "agents:run")
	d.allow == true
	d.reasons == []
}
