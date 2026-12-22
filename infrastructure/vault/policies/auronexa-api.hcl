# Vault policy for the API and MCP server processes (AppRole `auronexa-api`, ADR-045).
# Least privilege: read the platform secrets it needs, request short-lived database logins,
# renew/revoke its own token and leases. No write, list or admin capability anywhere.

path "auronexa/data/platform/llm" {
  capabilities = ["read"]
}

path "auronexa/data/platform/services" {
  capabilities = ["read"]
}

# Tenant-scoped secrets: the application only ever reads the current request tenant's path.
path "auronexa/data/tenants/*" {
  capabilities = ["read"]
}

path "database/creds/auronexa-app" {
  capabilities = ["read"]
}

path "sys/leases/renew" {
  capabilities = ["update"]
}

path "sys/leases/revoke" {
  capabilities = ["update"]
}

path "auth/token/renew-self" {
  capabilities = ["update"]
}

path "auth/token/revoke-self" {
  capabilities = ["update"]
}

path "auth/token/lookup-self" {
  capabilities = ["read"]
}
