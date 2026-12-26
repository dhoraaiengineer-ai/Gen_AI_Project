# ADR-053 — Tamper-evident audit, AI risk register, incident response, governance observability

**Status:** accepted (Phase 15, 2026-12-26) · **Relates to:** ADR-042, ADR-047–ADR-052,
`CLAUDE.md` capabilities 14, 16, 18 and 19, MT-13 (Phases 15–17)

## Context

The audit log was already append-only (trigger, revoked UPDATE/DELETE, PII-redacted details,
request and trace ids) and tenant-isolated. But an administrator could disable the trigger and
rewrite history without detection. Missing:

- an AI risk register;
- an incident process tying the kill switches together;
- metrics, alerts and dashboards for the governance controls built in Phases 9–14.

## Decision

**Tamper-evident audit** (capability 14).
- Every `audit_logs` row stores `prev_hash` and
  `row_hash = sha256(prev_hash ␟ canonical row)`, chained per tenant.
- A BEFORE INSERT trigger computes them under a per-tenant advisory lock, so the chain has a
  single writer per tenant.
- The existing history was chained by the migration.
- `verify_audit_chain()` recomputes the current tenant's chain and returns the rows checked and
  the first row that does not match. It is exposed as `GET /api/v1/governance/audit-integrity`
  (`audit:read`).
- Editing or deleting any row, even with the trigger disabled, breaks the chain from that row on.

**AI risk register** (capability 16): `ai_risks` records key, title, description, affected
system, owner, likelihood and impact (1–5), a generated score, treatment
(mitigate/accept/transfer/avoid), status (open/mitigating/accepted/closed), controls and a review
date, with overdue reviews flagged.
- Platform risks (no tenant) are visible to every tenant and only operators change them. Tenants
  keep their own risks.
- The register is seeded with eight risks found while building Phases 8–14:
  - no production malware scanner;
  - baseline model approvals without evidence;
  - `meteorjson`;
  - advisories without fixes;
  - paraphrased injection;
  - inline checkpoint primitives;
  - the shared HMAC key;
  - cost estimates.
- API: `GET /api/v1/governance/risks` (`governance:read`) and
  `PUT /api/v1/governance/risks/{key}` (`admin:manage`, tenant risks).

**Incidents** (capability 19).
- `incidents` records severity (sev1–4) and moves open → contained → resolved → closed. A
  database constraint means closing requires the post-incident review. An incident can be linked
  to a risk.
- `incident_actions` is the append-only response record.
- The operator tool `scripts.incident` (admin connection) opens, contains, restores, resolves and
  closes incidents. Containment uses the existing kill switches and records each action:
  - model suspension (ADR-047, within about 15 s);
  - agent suspension (ADR-042, within about 10 s);
  - stopping all runs by suspending the supervisor (ADR-048: new runs get 503).
- Credential revocation is a Vault lease revocation, recorded as a note.
- Tenants can open and track their own incidents through the API
  (`/api/v1/governance/incidents…`): auditors read, administrators change.

**Observability** (capability 18). New metrics:
- `auronexa_workflow_runs_total{status}`;
- `auronexa_llm_gateway_refusals_total{reason}`;
- `auronexa_model_refusals_total{purpose}`;
- the safety events from ADR-052.

Four alert rules cover a spike in guardrail blocks, a tenant budget being exhausted, model
refusals and failing or timed-out runs; all 15 rules validate with `promtool`. A Grafana row
"Governance" adds four panels. Existing coverage stays: OpenTelemetry traces (Jaeger), HTTP, LLM,
tool, MCP, A2A, policy and authentication metrics, circuit breakers and readiness.

**Resilience** is unchanged and now visible: circuit breakers and bounded retries (LLM, A2A,
tools), fallbacks to deterministic answers, fail-closed governance dependencies, and run budgets
and cancellation (ADR-048).

## Verification

- Integration tests (7), run as the application role plus an administrator:
  - the chain is intact after inserts;
  - an administrator's edit with the trigger disabled is detected at exactly that row, and
    restoring the value makes the chain intact again;
  - each tenant has its own chain;
  - platform risks are shared while tenant risks are not;
  - the application cannot edit platform risks (no rows under RLS);
  - the incident lifecycle is enforced (an invalid transition is refused, closing needs the
    review) and its response record is complete;
  - closed incidents refuse new actions, and incidents are invisible to the other tenant;
  - the response record is append-only.
- The isolation test caught that the new tables' read policy was not named `tenant_isolation`.
  It was renamed, so every tenant table keeps an isolation policy.
- Live drill, 10/10:
  - the audit chain was intact (42 rows);
  - the register listed 8 risks, highest score first, and the analyst got 403;
  - the operator opened a platform incident and contained it (market agent and all runs
    suspended);
  - new runs got 503 during containment and worked again after restore;
  - closing required a review;
  - the tenant's compliance officer saw the full response record.

## Consequences and limits

- The chain is tamper-evident, not tamper-proof: someone with full database rights could rewrite
  the whole chain consistently. Anchoring the chain head outside the database (signed exports, or
  Azure immutable storage in Phase 18) closes that gap.
- Verification walks the tenant's whole chain, which is linear in audit size. Periodic
  checkpoints would be needed at high volume.
- Incident containment is an operator action by design: the application role cannot change
  platform registries.
