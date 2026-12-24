# ADR-050 — Governed conversation and agent memory

**Status:** accepted (Phase 12, 2026-12-24) · **Relates to:** ADR-026, ADR-048, ADR-049,
`CLAUDE.md` capabilities 11 and 20, MT-13 (Phase 12)

## Context

Conversation memory had two tiers: short-term turns in Redis and long-term `conversations` and
`messages` rows. Gaps:

- **Short-term keys named tenant and conversation only.** When the conversation store failed, the
  caller's conversation id was reused unconfirmed, and another user's recent turns in the same
  tenant could be read back.
- **The raw question was stored**, including personal data and blocked input (which may hold a
  pasted secret).
- **Memory had no classification.** A user whose clearance was lowered kept seeing remembered
  confidential answers.
- **Conversations never expired, and nobody could erase one.**
- Message writes did not check the owner, and turns had no provenance.

## Decision

**Owner-scoped everywhere.**
- Short-term keys are `mem:<tenant>:<user>:<conversation>`.
- A caller-supplied conversation id is used only once the store confirms this user owns it.
  Otherwise the user gets their own conversation, or no memory for that turn if the store is down.
- Every repository read, write and delete names the owner, and RLS confines rows to the tenant.

**Minimized.**
- Only the question the run actually used is kept: the PII-redacted text from the report.
- Blocked input is never remembered.

**Classified.**
- A document-grounded turn (knowledge-base evidence) records the user's data ceiling; other turns
  are `internal`.
- Messages store their classification, and a conversation records the highest of its messages.
- Short-term reads drop turns above the reader's current clearance. History reads replace those
  messages with a placeholder and strip their metadata.

**Provenance.** Each turn keeps its request id, intent, portfolio, cited documents and models
used.

**Retention and erasure.**
- A conversation expires `retention.conversation_days` after its last activity (tenant setting:
  Northwind 90, Contoso 30, default 90).
- An hourly job calls `purge_expired_conversations()`, a narrow SECURITY DEFINER function that
  deletes expired conversations; their messages cascade.
- Short-term turns expire after 24 h.
- `DELETE /api/v1/conversations/{id}` erases the caller's own conversation, both history and
  short-term memory, and is audited.
- Messages cannot be rewritten (the application role has no UPDATE on them).

**Agent memory.** Agents keep nothing beyond a run. Their state lives in the run's encrypted,
tenant-isolated checkpoint, which is deleted when the run ends (ADR-048). There is no
cross-session agent memory store, by design.

## Verification

- Unit tests (6):
  - another user's conversation id is never used;
  - only the redacted question is stored, and blocked input never is;
  - classification and provenance are recorded;
  - lowered clearance hides sensitive turns;
  - erasure removes history and short-term memory;
  - a request without a user gets no memory.
- The old test that expected the caller's id to be kept when the store is down now expects no
  memory instead.
- Integration tests (6), run as the application role:
  - conversations are found only with their owner, even within a tenant, and never from another
    tenant;
  - messages above clearance come back hidden;
  - expiry follows the tenant's retention (Contoso: 30 days);
  - the owner can erase a conversation;
  - the purge removes only expired conversations;
  - messages cannot be rewritten.
- Live, 10/10:
  - the follow-up kept the portfolio through memory;
  - the stored question read "… email me at [EMAIL]";
  - the assistant turns carried provenance;
  - another user got their own conversation and 404s when reading or deleting this one;
  - the owner's delete removed both the history and the short-term memory.

## Consequences and limits

- The headline stored for a turn is the report headline. It may restate confidential facts, which
  is why the turn is classified with the user's ceiling.
- The purge runs in each API process. It is idempotent, so several instances purging is harmless.
- Retention exports (copy-out before deletion) and tenant offboarding are Phase 15 and 17 topics
  (capability 20).
