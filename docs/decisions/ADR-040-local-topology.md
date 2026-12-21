# ADR-040 — Local topology: Supabase CLI plus supporting services in Compose

**Status:** accepted (Phase 2, 2026-12-21) · **Relates to:** ADR-039, `CLAUDE.md` §2.1–2.2, MT-1, MT-13

**Context.** FinAgent ran its own Postgres in Compose and used hosted Supabase for data and sign-in.
Auronexa GovernAI needs the Supabase CLI stack locally (PostgreSQL, pgvector, Storage), Keycloak as
the only identity provider, OPA, Vault and Redis, on a 12 GB development machine.

**Decision.**

| Concern | Choice |
|---|---|
| Database + Storage | Supabase CLI 3.5.0 (`npm run db:start`), config in `supabase/config.jsonc`. Auth, Realtime, Edge Functions, analytics, mail catcher, S3 protocol and Storage vector buckets **disabled**; PostgREST and imgproxy **excluded** at start. `auto_expose_new_tables=false`. Private `documents` bucket (20 MiB, allow-listed document MIME types). |
| Supporting services | `docker-compose.yml`, project `auronexa`: Keycloak 26.8.1 (`start-dev`, :8180, fixed issuer `http://127.0.0.1:8180`), OPA 1.23.0-static (:8181), Vault 2.2.2 (dev mode, :8200), Redis 7.4.12 (:6390, password required). Monitoring and the existing app containers are opt-in profiles. |
| No duplicate database | The Compose `postgres` service and its volume are removed; app containers reach the Supabase CLI database through `host.docker.internal:54322`. |
| Exposure | Every published port binds to `127.0.0.1`. |
| OPA | Policies load read-only from `infrastructure/opa/policies` (default deny). `--authorization=basic` with `infrastructure/opa/system/authz.rego`: only health checks and `POST /v1/data/auronexa/...` decisions are allowed over HTTP, so policies cannot be replaced at runtime. |
| Secrets | Four local-only secrets in `.env` with no fallbacks (Compose refuses to start without them): Keycloak admin, Vault dev root token, Redis, Grafana. |
| Hardening | `cap_drop: ALL`, `no-new-privileges`, non-root users, read-only root filesystems where the image allows it (OPA, Redis, app), memory limits (Keycloak 1 GB, Vault 256 MB, Redis 192 MB, OPA 128 MB). |
| Versions | Every image and the CLI are pinned to exact versions released at least two weeks before adoption. |

**Consequences.**
- Keycloak `start-dev` (embedded dev database) and Vault `-dev` (in-memory, auto-unsealed, root
  token) are for local development only. Phase 4 adds the realm and clients; Phase 7 replaces
  Vault dev mode with persistent storage, unsealing and scoped policies.
- The backend still points at hosted Supabase until Phase 3 creates the Supabase migrations and
  moves it to the local database. With Redis now password-protected, a backend run from the host
  uses its in-process fallback until `REDIS_URL` includes the password.
- The app profile still signs in through the old hosted Supabase Auth project until Keycloak
  replaces it (Phases 4 and 16).
- Supabase CLI containers live on their own Docker network; services in Compose reach them only
  through the host.

**Mitigation (owner decision A, 2026-12-21).** Windows Firewall rule
`Auronexa-Block-Supabase-LAN` blocks inbound TCP 54320–54329 on every profile (loopback is not
filtered), so the Supabase ports are reachable from this machine only. The health check verifies
the rule and fails if it is missing. The unauthenticated local MCP endpoint stays a WARN: it is
local-only and grants no more than the CLI's well-known local database password already does. It
is closed for real by a least-privilege application database role (Phases 3 and 6) and by
re-evaluating a newer Supabase CLI once it is eligible. Remove the rule (administrator):
`Remove-NetFirewallRule -Name Auronexa-Block-Supabase-LAN`.

**Findings during Phase 2 validation.**
- The Supabase CLI Docker stack (v3.5) publishes the API (54321), database (54322) and Studio
  (54323) on **all interfaces**; it has no bind-address option (`local.listen_address` applies only
  to the experimental native stack). The database uses the CLI's well-known local password.
- The API gateway serves the CLI's **local MCP endpoint** (`:54321/mcp`) **without credentials**,
  including `execute_sql` and `apply_migration`. No config switch disables it.
- Current protection is Windows Firewall only (enabled on every profile, no inbound allow rule for
  Docker, network profile Public). `scripts/check-local-stack.ps1` reports both as WARN.
- Candidate mitigations: an explicit inbound-block firewall rule for 54321–54323 (needs
  administrator rights), or the experimental native stack bound to 127.0.0.1.
- With Supabase Auth disabled, `supabase status` prints no API keys. Phase 8 must derive the
  backend's Storage credential deliberately (and keep it server-side).
- Measured memory with all default services up: about 1.7 GB (Keycloak about 840 MB).
