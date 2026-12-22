# ADR-044 — Least-privilege database role, enforced RLS and document ABAC

**Status:** accepted (Phase 6, 2026-12-22) · **Relates to:** ADR-026, ADR-041, ADR-042, ADR-043,
`CLAUDE.md` capability 5, MT-3, MT-4, MT-12 · **Closes:** assessment risk R1

## Context

The API connected as `postgres` (BYPASSRLS on Supabase): the `tenant_isolation` policies never
applied to backend queries, so tenant isolation rested on one ORM hook. Document permissions
ignored classification: any `documents:write` role could delete a confidential document it could
not read, or upload with a classification it could not read back.

## Decision

**Application role** `auronexa_app` (migration `…000500`): NOSUPERUSER, NOBYPASSRLS, NOINHERIT,
no CREATEDB/CREATEROLE, not a table owner, no DDL. It may read and write tenant tables; it may
only read reference data, tenants, identities, memberships, tenant settings and the agent
registry; it may only insert into `audit_logs`. Login + password are set by `scripts.db_roles`
from `DB_APP_PASSWORD` (Vault dynamic credentials replace this in Phase 7). The API uses
`DATABASE_URL` = this role; migrations, seeding, the Keycloak bootstrap and operator scripts use
`DATABASE_ADMIN_URL`. In Compose only the migrate job receives the admin URL; app containers get
admin/bootstrap secrets blanked.

**Trusted scope per transaction.** A SQLAlchemy `after_begin` hook runs
`set_config(..., is_local => true)` for `app.tenant_id`, `app.user_id`, `app.idp_issuer`,
`app.idp_subject` from server-side context variables (set only by authentication, tenant scopes
and identity resolution). Values vanish at commit/rollback, so pooled connections never leak
scope.

**Policies** (all rewritten to one expression, `public.current_tenant_id()`; the unused Supabase
JWT-claims branch is gone):
- Tenant tables: `tenant_id = current_tenant_id()` for USING and WITH CHECK.
- `agents`: platform rows (`tenant_id IS NULL`) or the current tenant's; writes never.
- `tenants`: the current tenant and tenants the resolved user belongs to.
- `app_users`: only the identity being resolved, or the resolved user.
- `tenant_memberships`: the current tenant's, or the resolved user's own.
- Reference tables: read-only for the app role. LangGraph checkpoint tables: app role full
  access (no tenant column; the runner checks the paused run's tenant; Phase 10 namespaces them).

**Document ABAC** (policy version `2026.12.22-2`): `data.json` maps each classification to the
permission it requires; any action on a `document` resource (upload, delete) is denied unless a
role grants that permission, and unknown classifications are denied. The upload and delete
presenters call `authorize()` with the document's classification before any work. The retrieval
filter (`CLASSIFICATION_ACCESS`) is derived from the same mapping.

## Verification

- 27 integration tests as `auronexa_app`: no scope → no tenant rows; Tenant A never sees or
  touches Tenant B, even by id; no cross-tenant insert, no tenant move, no writes to governance
  or reference tables, no audit deletion, no DDL; scope ends with the transaction.
- All repository integration tests run as the application role (76 pass).
- Live: the running API's connections are `auronexa_app` only; 13 auth and 7 policy checks pass.
- OPA 35 Rego tests; parity (real OPA vs mirror) over every role × classification.

## Consequences

- Fixed while adding RLS: the agent-registry cache was keyed by agent only, so one tenant's view
  could answer another tenant's check for the cache window; it is now keyed by (agent, tenant)
  and queried in that tenant's scope (regression test added).
- New tenant tables must keep `tenant_isolation` + `tenant_id_immutable` (integration tests fail
  otherwise) and need no extra grant (default privileges).
- Collection/document ACLs beyond classification arrive with ingestion and Storage (Phase 8).
