# ADR-045 — Vault for runtime secrets and short-lived database credentials

**Status:** accepted (Phase 7, 2026-12-22) · **Relates to:** ADR-040, ADR-044, `CLAUDE.md`
capability 6, §3.10, §3.11, MT-9, MT-13 (Phase 7)

## Context

Provider API keys, service tokens and the application's database password lived in `.env` and
were read straight into every process. `CLAUDE.md` requires Vault with least privilege, scoped
access, rotation, expiry and revocation, and fail-closed behaviour.

## Decision

**Vault configuration as code** (`infrastructure/vault/`), applied and verified by
`scripts.vault_bootstrap` with the dev root token (the only use of the root token):
- KV v2 `auronexa/`: `platform/llm` (provider keys), `platform/services` (Tavily, TypeSafe, MCP
  service token, metrics token, LangSmith), `tenants/<tenant id>/…` (tenant-scoped secrets).
- Database secrets engine: role `auronexa-app` creates a Postgres login per process —
  `NOSUPERUSER NOBYPASSRLS`, member of `auronexa_app` (same grants and RLS), `VALID UNTIL` the
  lease, 1 h default / 24 h max, dropped on revocation.
- Policy `auronexa-api`: read the platform paths and tenant paths, request database logins,
  renew/revoke its own token and leases. No write, list or admin capability.
- AppRole `auronexa-api` with role id / secret id from `.env` (stable across dev-mode restarts).

**Runtime** (`SECRETS_BACKEND=vault`, `src/secrets/runtime.py`, `src/providers/vault.py` on
`httpx` — no new dependency): API and MCP processes log in with the AppRole, load secrets (env
values for those fields are ignored), obtain a database login, then a background task renews the
token and lease and rotates to fresh credentials before the max TTL. Every pool asks the shared
credential holder for the current login when it opens a connection (SQLAlchemy `do_connect`,
psycopg pool connection class), so rotation needs no restart. Shutdown revokes the lease (Vault
drops the login) and the token. Vault unreachable or refusing at start-up → the process does not
start; readiness also requires Vault.

**Tenant secrets** are read only for the current request tenant (`tenant_secret(name)`), never a
caller-supplied tenant; names are validated (no path traversal).

## Verification

- Bootstrap verification as the AppRole (11 checks): login; read own secrets; refused admin
  paths, mounts, metadata, database config and any write; database login is an `auronexa_app`
  member without RLS bypass and sees no tenant rows unscoped; revocation drops the login.
- Unit tests against a fake Vault (10): env keys ignored, refused/unreachable Vault fails closed,
  renew vs rotate, revoke at shutdown, tenant-scoped reads, no secret in reprs.
- Live: API connected as `v-approle-auronexa-…`; auth 13/13 and policy 7/7; with Vault stopped
  the API refused to start.

## Fixed while doing this

- Since ADR-044 the LangGraph checkpointer could not start under the application role:
  `AsyncPostgresSaver.setup()` issues `CREATE TABLE IF NOT EXISTS`, which needs CREATE on the
  schema even when the tables exist. Approval pauses would have failed. `Checkpointer.start` now
  only verifies the checkpoint tables are at LangGraph's version (they come from migrations);
  regression test `tests/integration/test_checkpointer_app_role.py`.
- Dev-mode Vault forgets leases on restart, so it never revokes logins issued before; the
  bootstrap now drops expired `v-approle-auronexa-*` logins.

## Consequences

- Vault dev mode is in-memory: rerun the bootstrap after it restarts. Persistent storage with
  unsealing is not built locally; the Azure target is Key Vault + Managed Identity (Phase 18),
  where storage and unsealing are managed.
- `.env` still seeds Vault with provider keys locally (operator input). In shared environments
  operators write them to the secret store directly.
- A hard-killed process keeps its database login until the lease expires (≤ 1 h).
- The static `auronexa_app` login (`DB_APP_PASSWORD`) remains only for `SECRETS_BACKEND=env`.
- Root-credential rotation of the database connection is not used locally: it would change the
  Supabase CLI's `postgres` password.
