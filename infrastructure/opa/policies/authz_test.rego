package auronexa.authz_test

import data.auronexa.authz

test_deny_without_input if {
	not authz.allow
}

test_deny_even_for_privileged_looking_input if {
	not authz.allow with input as {
		"subject": {"id": "u-1", "roles": ["admin"]},
		"tenant": {"id": "t-1", "status": "active"},
		"action": "documents:read",
		"resource": {"type": "document", "tenant_id": "t-1"},
	}
}

test_deny_cross_tenant_input if {
	not authz.allow with input as {
		"subject": {"id": "u-1", "tenant_id": "t-1"},
		"action": "documents:read",
		"resource": {"type": "document", "tenant_id": "t-2"},
	}
}
