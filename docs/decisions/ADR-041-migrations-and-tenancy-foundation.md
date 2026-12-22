# ADR-041 — Supabase migrations, tenancy foundation and trusted request context

**Status:** accepted (Phase 3, 2026-12-22) · **Relates to:** ADR-026, ADR-039 (D3), ADR-040,
`CLAUDE.md` §2.1, §11, MT-2, MT-4, MT-13

## Context

FinAgent's schema lived in four Alembic revisions applied to hosted Supabase. Auronexa needs
version-controlled Supabase migrations on the local CLI stack (D3), a server-side identity and
membership model (a token's tenant claim is not authoritative, MT-2), and an immutable request
context that later phases can rely on.

## Decision

**Migrations.** `supabase/migrations/*.sql` is the schema source of truth.
- `20261222000100_baseline.sql` is generated from Alembic head (`alembic upgrade head --sql`,
  bookkeeping removed, `%%` unescaped). It was verified against an Alembic-built database:
  identical `pg_dump --schema-only`, privileges, RLS flags and policies (0 differences).
- The local stack uses the Supabase CLI (`npm run db:migrate`). Every other database (integration
  tests, CI's plain PostgreSQL, Azure later) uses the portable runner
  `uv run python -m scripts.apply_migrations` (`src/db/migrate.py`). Both record applied versions
  in `supabase_migrations.schema_migrations`, so they agree.
- Migrations are portable: Supabase-only roles are handled conditionally; pgvector stays in
  `public` (works unchanged on Azure Database for PostgreSQL).
- Alembic revisions 0001–0004 are frozen history (architecture test). The Alembic library stays
  as a dependency only for `compare_metadata`: `tests/integration/test_schema_drift.py` fails when
  the SQLAlchemy models and the migrated schema disagree.

**Data API lockdown** (`…000200`). `anon`, `authenticated` and `service_role` (BYPASSRLS on
Supabase) have no privileges on application tables, now or by default for new tables.

**Tenancy foundation** (`…000300`).
- `app_users` — one row per identity-provider issuer + subject (not per tenant).
- `tenant_memberships` — user × tenant × role × status (`active`/`suspended`/`revoked`, revoked
  requires `revoked_at`). The server-side source of truth for tenant access.
- `tenant_settings` — per-tenant limits, retention and model policy (JSON); a missing row means
  platform defaults. Tenant settings may only narrow platform policy.
- `tenants.status` adds `offboarding`.
- `tenant_id` is **immutable** on every table that has it (`tenant_id_immutable` trigger); new
  tenant tables must add it (integration test).
- Legacy `users` rows are copied to identities/memberships with issuer `supabase-legacy`.
- `AppUser`/`TenantMembership` are not `TenantScoped`: they are read while the tenant is being
  established. `IdentityRepository` filters explicitly by subject and tenant;
  `active_membership()` answers only when user, membership and tenant are all active.

**Request context.** `src/core/request_context.py`: frozen `RequestContext` (tenant, user,
subject, issuer, roles, membership, request/trace ids, agent id, read-only attributes), bound per
request by the authentication dependency only; `require_context()` denies when absent; a
`ContextResolver` protocol is the seam Phase 4 implements with Keycloak + memberships.

**Readiness.** When `OPA_URL`, `KEYCLOAK_ISSUER_URL` or `VAULT_ADDR` is set, `/health/ready`
requires that service (unauthenticated health probes, no response data returned) and reports
503 when it is down — fail closed. Redis stays out: it degrades to the in-process store by design.

**Local database.** The backend now uses the local Supabase database (`.env` `DATABASE_URL`;
previous `.env` kept as `.env.backup-phase3`). The hosted project is no longer used for data.

## Consequences

- The backend still connects as `postgres` (BYPASSRLS on Supabase), so RLS is not yet a backstop
  for backend queries. Phase 6 introduces a non-owner application role, `FORCE ROW LEVEL
  SECURITY` and `SET LOCAL app.tenant_id`; membership lookups will then need an explicit policy.
- Sign-in is still the hosted Supabase Auth project until Phase 4; its users' tenant ids match the
  seeded tenants, so the existing app keeps working against the local data.
- The knowledge base is empty locally: re-ingestion waits for local embeddings (D5, Phase 8)
  rather than spending provider quota on vectors that would be discarded.
- Integration tests run locally against `auronexa_test` (`scripts/reset-test-db.ps1`), never the
  main database.
