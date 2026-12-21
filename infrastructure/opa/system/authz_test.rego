package system.authz_test

import data.system.authz

test_health_allowed if {
	authz.allow with input as {"method": "GET", "path": ["health"]}
}

test_decision_query_allowed if {
	authz.allow with input as {"method": "POST", "path": ["v1", "data", "auronexa", "authz", "allow"]}
}

test_policy_upload_denied if {
	not authz.allow with input as {"method": "PUT", "path": ["v1", "policies", "evil"]}
}

test_policy_delete_denied if {
	not authz.allow with input as {"method": "DELETE", "path": ["v1", "policies", "authz.rego"]}
}

test_data_write_denied if {
	not authz.allow with input as {"method": "PUT", "path": ["v1", "data", "auronexa"]}
}

test_reading_system_policy_denied if {
	not authz.allow with input as {"method": "POST", "path": ["v1", "data", "system", "authz"]}
}

test_listing_policies_denied if {
	not authz.allow with input as {"method": "GET", "path": ["v1", "policies"]}
}
