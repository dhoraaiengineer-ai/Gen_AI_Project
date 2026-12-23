# ADR-048 — Agent runtime governance: isolated encrypted checkpoints, budgets, cancellation

**Status:** accepted (Phase 10, 2026-12-23) · **Relates to:** ADR-029, ADR-042, ADR-044,
ADR-045, `CLAUDE.md` capability 9, MT-13 (Phases 9–10)

## Context

Supervisor runs (LangGraph) already had per-agent timeouts, A2A retries with backoff, tool
timeouts, bounded tool loops, a per-request token budget and an agent kill switch for tool calls.
Missing:

- **Checkpoints were neither tenant-isolated nor encrypted.**
  - The tables had no tenant column, and the application role could read every paused run. Only
    the runner's tenant check stood in the way.
  - Values were stored in plaintext.
  - Every run's state was kept indefinitely.
- **The checkpoint thread id was the request id**, which callers can set through `X-Request-ID`.
  A user could therefore aim a new run at a colleague's paused run and overwrite it.
- **Runs had no limits or record.** There was no wall-clock limit for a whole run, no step limit,
  no cancellation, no way to stop all runs, and no record of how a run ended.

## Decision

**Checkpoints are tenant-isolated in the database** (migration `20261222000800`).
- `checkpoints`, `checkpoint_blobs` and `checkpoint_writes` gained `tenant_id`, with RLS on
  `tenant_id = current_tenant_id()` and an immutable-tenant trigger.
- The column defaults to `current_tenant_id()`, so the row's tenant comes from the connection's
  trusted scope and never from graph state.
- `TenantScopedSaver` sets `app.tenant_id` from the request's tenant around every statement and
  clears it afterwards; the pool's `reset` also clears it. Checkpoint I/O without a tenant in
  context is refused.
- The migration ledger is read-only for the application.
- Existing rows: paused runs took their tenant from their approval; all other rows (finished
  runs) were removed.

**Checkpoints are encrypted.**
- Every serialized value (channel blobs, pending writes) is AES-256-GCM encrypted with a random
  nonce and the tenant id as associated data. A row copied into another tenant does not decrypt,
  and a tampered row is refused.
- The key is `CHECKPOINT_ENCRYPTION_KEY`: 32 bytes, base64, kept in Vault
  `auronexa/platform/services`. It is required: without it the checkpointer refuses to start, so
  runs cannot pause and nothing is stored in plaintext.
- LangGraph's `EncryptedSerializer` would silently load unencrypted data;
  `StrictEncryptedSerializer` refuses it, so there is no downgrade path.

**Retention.**
- The runner deletes a run's checkpoints when the run ends: completed, blocked, failed, timed out
  or cancelled.
- Only runs paused for a human decision keep state, and resuming deletes it at the end.

**Thread ids are server-generated** (`run_<uuid>`), independent of the request id. Approvals
store the thread id, and only the approval record leads to a paused run.

**Budgets and cancellation** (`RunControl`):
- Each run executes as its own supervised task, bounded by `RUN_TIMEOUT_SECONDS` (default 180 s,
  wall clock) and `RUN_MAX_STEPS` (default 60, the LangGraph recursion limit). These sit on top of
  the existing per-agent, tool, retry, iteration and token limits.
- Cancellation sets a per-tenant, per-thread flag in the shared key-value store (Redis). The
  instance running the task polls it every `RUN_CANCEL_POLL_SECONDS` and cancels the task, so
  cancelling works across API instances.
- Streaming uses the same supervision: the graph runs in a producer task, and a timeout or
  cancellation ends the stream with an `error` event (`run_timed_out` or `run_cancelled`), then
  `done`.

**Runtime kill switch.**
- Before any work, the `supervisor` agent must be available for the tenant in the agent registry.
- `scripts.agent_status set supervisor suspended` stops new runs for every tenant (503
  `runtime_disabled`); a tenant-scoped record stops them for one tenant.
- It takes effect within the registry cache window (about 10 s).

**Run records** (`workflow_runs`; tenant-scoped RLS; the application cannot delete them). Each
row holds:
- request id and thread id;
- user and role;
- status: `running`, `completed`, `paused`, `blocked`, `failed`, `timed_out` or `cancelled`;
- timing, tokens, estimated cost and models used;
- any error, and who requested cancellation and when.

**API**:
- `GET /api/v1/runs/{requestId}` returns a run's status to its owner or to auditors
  (`audit:read`).
- `POST /api/v1/runs/{requestId}/cancel` cancels a run; the owner or an administrator
  (`admin:manage`) may do this.
- Anyone else gets 404, so the existence of a run is not leaked. The thread id is never returned.
- A paused run cannot be cancelled this way (409): its approval must be decided.

## Verification

- Unit tests (15):
  - kill switch refuses before any work;
  - the wall-clock budget, the step limit, a cancel from a second instance and cancelling a stream
    each stop the run and record the outcome;
  - finished runs leave no checkpoints, while paused runs keep theirs until decided;
  - the cipher round-trips, other tenants and tampered rows are refused, plaintext is refused, no
    tenant means no I/O, keys are validated, and the checkpointer will not start without a key.
- Approval tests now resume through the approval's thread id, and a request id is refused as a
  thread.
- Integration tests (6), run as the application role:
  - checkpoint round trip;
  - a paused run is invisible to another tenant through both the saver and raw SQL;
  - rows carry the writer's tenant, and blobs are AES-GCM ciphertext;
  - inserting a checkpoint for another tenant is refused;
  - the migration ledger is read-only;
  - run records are tenant-isolated and cannot be deleted.
- Live through the API with Vault: 15/15.
  - A rebalance paused, with 15 encrypted rows stamped with the tenant.
  - Run visibility: the analyst and the other tenant got 404, compliance got 200.
  - After the approval was rejected, the run completed and all of its checkpoints were deleted.
  - With the supervisor suspended, runs got 503; once reactivated, they got 200.
- Live cancellation: a running chat cancelled from a second request returned
  `409 run_cancelled`, and the run was recorded as `cancelled`.

## Consequences and limits

- Primitive channel values that LangGraph keeps inline in `checkpoints.checkpoint` (ids, role,
  the PII-redacted question) are not encrypted. They are protected by RLS, the least-privilege
  role and retention: only paused runs keep them.
- A cancelled or timed-out run stops at the next await. A tool call that already reached an
  external system is not rolled back. Write tools only create drafts (approval-gated), so no
  order is ever executed.
- Paused runs whose approval expires keep their (encrypted) checkpoint until the approval is
  decided or the data is purged. The expiry purge belongs with retention jobs in Phase 15.
- Bookkeeping failures (the `workflow_runs` insert or update) are logged and never block an
  answer. Cancellation needs the run record to find the thread, so a run that could not be
  recorded cannot be cancelled through the API (its time budget still applies).
- Key rotation: a new `CHECKPOINT_ENCRYPTION_KEY` makes existing paused runs unreadable. Rotate
  when no approval is pending, or decide the pending approvals directly; the approvals presenter
  falls back to recording the decision without resuming.
