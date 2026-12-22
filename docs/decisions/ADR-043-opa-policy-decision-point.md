# ADR-043 — OPA as the policy decision point

**Status:** accepted (Phase 5, 2026-12-22) · **Relates to:** ADR-040, ADR-042, `CLAUDE.md`
capability 4, §3.3, §3.11, MT-3

## Context

Authorization lived in Python (`rbac.py` constants, `has_permission`) with an unused
`role_permissions` table. `CLAUDE.md` requires OPA/Rego as the policy decision point (PDP),
application policy enforcement points (PEPs), versioned policies with tests, audit, default deny
and fail-closed behaviour.

## Decision

**Policy** — `infrastructure/opa/policies/auronexa/authz.rego` (package `auronexa.authz`), default
deny. `decision` returns `{allow, reasons[], policy_version}`. Deny reasons: missing tenant
context, missing/unknown action, no role grants the action, tenant mismatch, inactive tenant,
resource of another tenant. Tenant and action must be non-empty strings: Rego's `not` does not
catch `null`, and a null tenant would otherwise have been allowed — found by the parity test
below before release.

**Data** — `policies/auronexa/data.json` (→ `data.auronexa`): policy version, permissions, roles
(rank, description, grants), approver roles. It is the single source of truth: OPA evaluates it;
`src/security/rbac.py` loads the same file only for display, seeding and early UX checks. The
initial grants were generated from the previous Python constants (no behaviour change).

**PEPs**
- Routes: `require_permission(...)` (and `limited(...)`) send verified facts only — user id, role
  from the membership, tenant id and status `active` (just verified by membership resolution).
- Tools: the tool registry sends action = tool permission, resource = the tool, the agent key;
  this applies in the API process and in every MCP server.
- Denials are audited (`policy.decision`, reasons, policy version). An unreachable, non-200,
  undefined or malformed PDP answer raises `PolicyUnavailable` → HTTP 503 or a denied tool call.
  There is no allow-on-error path.

**PDP implementations** — `OpaPdp` (`src/providers/opa.py`, 2 s timeout, metrics
`auronexa_policy_decisions_total{outcome}` and latency) whenever `OPA_URL` is set.
`EmbeddedPdp` (`src/policies/pdp.py`) mirrors the Rego for offline tests and OPA-less local runs
only; settings refuse to start in `staging`/`production` without `OPA_URL` and
`KEYCLOAK_ISSUER_URL`. `tests/integration/test_policy_parity.py` (needs `OPA_TEST_URL`) proves OPA
and the mirror agree on every role × action plus tenant and malformed-input edge cases.

**Policy integrity** — policies load read-only from disk; OPA's HTTP API refuses policy and data
writes (`infrastructure/opa/system`, ADR-040). Tests: 29 Rego tests (`opa test`), `opa fmt` check
in CI, Python unit tests for both PEPs and for strict result parsing, live checks (allow, deny,
audit row, 503 with OPA stopped, recovery).

## Consequences

- Changing a grant = edit `data.json` (bump `policy_version`), `opa test`, restart OPA.
- The supervisor's per-intent pre-check and the RAG classification filter still read grants
  locally (same file); the authoritative checks happen at the route and tool PEPs.
- Phase 6 extends the policy with ABAC (document classification, collection and document ACLs)
  and adds database RLS as defence in depth under a non-owner application role.
- The `roles`/`permissions` tables remain a seeded, read-only reflection of `data.json`.
