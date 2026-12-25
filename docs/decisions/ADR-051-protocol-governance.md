# ADR-051 — Protocol governance: signed MCP delegation and A2A wire controls

**Status:** accepted (Phase 13, 2026-12-25) · **Relates to:** ADR-036, ADR-042, ADR-045,
ADR-048, `CLAUDE.md` capability 12, MT-13 (Phases 13–14)

## Context

**MCP over HTTP.** When tools ran as separate MCP servers (`MCP_TRANSPORT=http`), a server checked
one shared service token and then trusted the tenant, role, user and agent read from the request
`_meta`. Anyone holding the token, for example a compromised container, could call any tool as
any tenant and role. Replies from MCP servers were parsed without a size limit.

**A2A over HTTP.** The endpoint already replaced the wire context with the authenticated caller's.
But:
- the envelope schema accepted unknown fields;
- payloads were unbounded, and callers could ask for 10-minute timeouts;
- the agent card's accepted roles were not enforced, and nor was the agent kill switch;
- an outside caller could send `upstream` and `upstream_data`: findings that agents pass to model
  prompts as if another agent had produced them.

Tool inputs were already strict pydantic models (`extra="forbid"`, length limits), and the tool
registry re-checks the agent's allowed tools, the role and the tenant on every call.

## Decision

**Signed, audience-bound, single-use delegation** (`src/security/delegation.py`).
- For each call over HTTP, the API signs the `ToolContext` (tenant, user, role, agent, request,
  trace) with HMAC-SHA256: `v1.<claims>.<mac>`.
- The claims also carry `iss`, `aud = mcp:<server>`, `iat`, `exp` (60 s) and a random `jti`.
- The server verifies:
  - the MAC, compared in constant time;
  - the issuer and the audience (its own name only);
  - the validity window (5 s leeway);
  - that the `jti` was never used before (shared key-value store, so it works across replicas).
- It then builds the context from the claims only. Any failure returns `unauthorized` without
  running the tool, and a warning is logged.
- The key is `MCP_CONTEXT_SIGNING_KEY` (at least 32 bytes, Vault `platform/services`). MCP servers
  refuse to start without it.
- Fail-closed choices:
  - the gateway never sends an unsigned identity over HTTP;
  - the service token is still required (transport authentication), but on its own it no longer
    grants any tenant;
  - in-process MCP (one process, no network) keeps the plain context.

**Untrusted MCP replies.** Replies are capped at 512 KB, must be a JSON object for the tool that
was called, and are validated as `ToolResult`. Anything else is a transport error, not data.

**A2A wire controls** (`src/a2a/server.py`):
- a strict envelope and context schema (`extra="forbid"`, id lengths), with a 422 for invalid
  envelopes;
- a 64 KB payload limit;
- the timeout clamped to 60 s;
- the agent card's `accepts_roles` enforced;
- the agent registry's kill switch (`availability`) checked;
- `upstream` and `upstream_data` stripped and `context.upstream` emptied, because only the
  in-process supervisor may hand one agent's findings to another.

The context replacement from the JWT stays.

## Verification

- Security unit tests (13):
  - the context round-trips exactly;
  - missing or malformed tokens (6 cases), a wrong key, another audience, a replay, an expired
    token and a body swapped under a valid signature are all refused;
  - weak keys are rejected.
- MCP HTTP tests (8) against a real uvicorn server:
  - signed round trips, including parallel calls;
  - the registry still denies the viewer role;
  - a wrong service token is refused;
  - with no signer, the gateway refuses locally;
  - the service token with a forged signature is refused by the server;
  - tenant scoping is preserved.
- A2A tests (7, 5 new):
  - unknown fields are refused, as is a role the card does not accept;
  - a suspended agent is refused, as is an oversized payload;
  - injected upstream findings are stripped and the timeout is clamped.
- Live, with all six MCP servers as separate HTTP processes and the API on `MCP_TRANSPORT=http`:
  - the risk analysis ran 16 tool calls with signed contexts;
  - a direct signed call succeeded;
  - the service token with a forged signature was refused;
  - an unsigned call was refused locally;
  - a replayed token was refused, and so was a token for another server;
  - the server recorded the signed calls under the signed tenant.

## Consequences and limits

- HMAC keys are shared between the API and the MCP servers. An asymmetric scheme (the API signs,
  servers hold only the public key) would also stop a compromised MCP server from minting
  contexts for other servers. It is planned with workload identity on Azure (Phase 18).
- A refused delegation is logged but not written to the audit log. Audit isolation and coverage
  are reviewed in Phase 15.
- Text inside tool results (news, document passages) still reaches model prompts. It is handled as
  untrusted by the existing sanitisation and the injection checks of Phase 14.
