# ADR-042 — Keycloak identity, server-side tenant resolution and the agent registry

**Status:** accepted (Phase 4, 2026-12-22) · **Relates to:** ADR-039, ADR-041, `CLAUDE.md`
capabilities 1–3, §2.1, MT-2, MT-3, MT-7, MT-12

## Context

FinAgent signed users in with hosted Supabase Auth and took tenant and role from the token's
`app_metadata`. `CLAUDE.md` makes Keycloak the only human identity provider and says a token's
tenant claim is not authoritative; agents need governed identities with a kill switch.

## Decision

**Realm** `auronexa` is version-controlled (`infrastructure/keycloak/realm-auronexa.json`, no
secrets) and applied by `scripts.keycloak_bootstrap` (idempotent): no self-registration,
email login, password policy (12+), brute-force lockout, 5-minute access tokens, 30-minute idle
sessions, refresh-token rotation (no reuse), OTP policy available, login and admin events on.

| Client | Type | Purpose |
|---|---|---|
| `auronexa-api` | bearer-only | Token audience; issues nothing |
| `auronexa-web` | public, Authorization Code + **PKCE S256**, no password grant | Browser sign-in |
| `auronexa-dev-cli` | public, password grant | **Local development only** (scripts, live checks) |

Both token-issuing clients add audience `auronexa-api`. The issuer is pinned with
`KC_HOSTNAME=http://127.0.0.1:8180`; containers fetch keys via `KEYCLOAK_JWKS_URL`.

**Token verification** (`src/security/auth.py`): JWKS, RS256/ES256 only, required `exp iat sub aud
iss`, issuer and audience match, `typ == Bearer` (ID and refresh tokens rejected), `azp` in
`KEYCLOAK_ALLOWED_CLIENTS`, 30 s clock leeway. No verifier or no database → every protected route
401 (fail closed).

**Tenant and role come from the database only.** Identity = (issuer, subject) → `app_users`;
tenant + role → `tenant_memberships`. Roles, groups or tenant ids in the token grant nothing.
- One usable membership → used. Several → the request must carry `X-Tenant-Id`, else 409
  `tenant_selection_required`. The header is verified; a foreign, unknown or malformed tenant gets
  the same 403 as a revoked membership (no tenant enumeration).
- Suspended/revoked membership, disabled identity, suspended/offboarding tenant → denied on the
  next request even while the token is valid (verified live).
- `GET /api/v1/me/tenants` (`require_identity`, no tenant yet) lists only the caller's own usable
  memberships for the picker.

**Agent registry** (`agents` table, migration `…000400`): key, scope (`platform` with no tenant,
or `tenant`), owner, purpose, status (`active`/`suspended`/`revoked`), risk level, allowed tools,
data access, model policy, version, expiry. The nine existing agents are platform-scoped records
whose grants equal the code allow-list (integration test). Every agent tool call must pass both the
code allow-list **and** the registry (active, unexpired, in scope for the caller's tenant, tool
granted); a registry read failure denies (fail closed); denials are audited. A tenant-specific
record overrides the platform one for that tenant only. Kill switch:
`uv run python -m scripts.agent_status set <agent> suspended --reason "..."` (reason mandatory,
effective within the 10 s cache window on every process).

**Frontend** (minimal, ahead of Phase 16): `oidc-client-ts` 3.5.0 redirect sign-in with PKCE;
tokens in `sessionStorage` (per tab); tenant picker for multi-tenant users; `X-Tenant-Id` on every
API call. `@supabase/supabase-js` removed. Next.js upgraded 16.4.0 → 16.4.6 (patch) to close
advisories including a critical image-optimization RCE and a proxy response-injection issue.

## Consequences

- Hosted Supabase Auth, `scripts.create_demo_users` and `scripts.verify_rls` are retired.
- Browser-held tokens remain exposed to XSS on this origin; Phase 16 should evaluate a
  backend-for-frontend (HTTP-only session cookie) and a strict Content Security Policy.
- MFA is configured (OTP policy) but not yet required for any role; Phase 14 should require a
  recent strong authentication (`acr`) for approvals and other high-risk actions.
- Agent identities are records, not credentials yet: agents do not hold their own tokens. Signed,
  scoped agent credentials for MCP/A2A arrive in Phases 7 and 13.
- `auronexa-dev-cli` must not be created outside the local realm.
- Remaining frontend audit findings are in development-only tooling (ESLint plugins, build
  helpers); production dependencies have one moderate finding (`semver`).
