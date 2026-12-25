# ADR-052 — AI safety hardening and human oversight of approvals

**Status:** accepted (Phase 14, 2026-12-25) · **Relates to:** ADR-048, ADR-049, ADR-051,
`CLAUDE.md` capabilities 13 and 15, MT-13 (Phases 13–14)

## Context

**Safety** (capability 13). Existing guardrails:
- block prompt injection, secrets and prohibited requests, and redact PII before any model sees a
  question;
- strip instruction-like lines from documents and tool results;
- block guarantee and advice language in outputs, require citations and refuse when the evidence
  is missing.

They matched plain text only, so zero-width characters, full-width letters, Cyrillic look-alikes
or a bidirectional override could hide an injection ("ign​ore previous instructions").
Safety decisions were also not measured.

**Oversight** (capability 15). Approvals had:
- pending, approved, rejected and expired-on-decision states;
- segregation of duties (the requester cannot approve);
- any `approvals:decide` role able to decide any amount.

There was no escalation, no cancellation and no sweep for expired approvals (paused runs kept
their checkpoints, the open item in ADR-048), and no history of who did what.

## Decision

**Normalised checks.** Every guardrail reads `normalise(text)`:
- NFKC, which folds full-width letters and ligatures;
- zero-width and joiner characters removed;
- direction controls turned into spaces (they separate words and reorder them on screen);
- common Cyrillic and Greek look-alikes mapped to Latin.

This applies to input checks, document and tool-result sanitisation, and output checks. Ordinary
text is unchanged.

**Safety events.** `auronexa_safety_events_total{kind}` counts each:
- input block, by reason;
- input flag (PII, execution request);
- context instruction removal;
- output block.

Dashboards and alerting follow in Phase 15.

**Approver authority.**
- Each approval records `required_role`. Proposals at or above the tenant's
  `limits.approval_escalation_value` (Northwind 1,000,000; Contoso 500,000; default 1,000,000)
  require a compliance officer; others accept a portfolio manager or a compliance officer.
- `decide` checks the approver's role on top of the existing rules: pending, not expired, not the
  requester.

**Lifecycle.**
- **Escalate:** any approver can raise a pending approval to compliance authority.
- **Cancel:** the requester or an administrator can withdraw it. The paused run is then resumed
  with the `cancelled` outcome, recorded and its checkpoints purged.
- **Expire:** `expire_due_approvals()` (a narrow SECURITY DEFINER function) runs in the hourly
  retention job. It marks overdue approvals in every tenant as `expired`, and each one's paused
  run is closed and purged in that tenant's scope.
- Pausing and resuming remain the run's interrupt and resume (ADR-048).

**Oversight record.** `approval_events` (tenant RLS; append-only for the application) records
`requested`, `escalated`, `approved`, `rejected`, `cancelled`, `expired` and `refused`, with actor,
role and note. Refused attempts that pass the route's permission check are recorded here. Route
denials are recorded by the policy decision point in the audit log. `GET /api/v1/approvals/{id}`
returns the history.

New routes: `POST /api/v1/approvals/{id}/escalate` (`approvals:decide`) and
`POST /api/v1/approvals/{id}/cancel` (proposers and approvers; requester or administrator
enforced).

## Verification

- Guardrail evasion tests (12):
  - six obfuscated injections are blocked: zero-width, full-width, Cyrillic in two triggers, soft
    hyphen and bidi override;
  - a secret split by a zero-width character is caught;
  - ordinary questions are unchanged;
  - obfuscated instructions in documents are removed;
  - obfuscated guarantee language is blocked;
  - normalisation works as described, and safety events are counted.
- Approval governance integration tests (6), run as the application role:
  - large proposals need a compliance officer, and a portfolio manager is refused;
  - after escalation only compliance can decide, and the history reads requested, escalated,
    refused;
  - only the requester or an administrator can cancel;
  - the expiry sweep covers both tenants, while each tenant's history stays invisible to the
    other;
  - the history is append-only.
- Live, 10/10:
  - a 61.6M rebalance required compliance, so a second escalation returned a conflict;
  - the analyst was stopped at the route, and an approver who was not the requester could not
    cancel;
  - the requester's cancel closed the paused run and purged its checkpoints;
  - the history read requested, refused, cancelled;
  - a zero-width plus Cyrillic injection over chat was blocked;
  - the expiry sweep expired an overdue approval and purged its run.

## Consequences and limits

- Pattern-based detection remains a first line of defence. Paraphrased or translated injections
  can still pass, which is why tool and document text is always treated as untrusted, agents call
  only allowed tools, and write actions only create drafts behind approval.
- The look-alike map covers common Cyrillic and Greek letters, not the full Unicode confusables
  table.
- "Escalate" always means compliance. Multi-level chains (for example a board for very large
  amounts) would need a configurable approval policy (OPA data) and are not built.
