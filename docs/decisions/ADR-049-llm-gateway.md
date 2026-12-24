# ADR-049 — LLM Gateway: tenant model policy, budgets, cost attribution, data ceiling

**Status:** accepted (Phase 11, 2026-12-24) · **Relates to:** ADR-029, ADR-047, ADR-048,
`CLAUDE.md` capability 10, MT-13 (Phase 11)

## Owner decision D9

The owner chose to keep **EURI** (the existing OpenAI-compatible key) as the primary provider
instead of adding an Anthropic key. Consequences:

- The gateway is provider-neutral, and EURI, Gemini and Groq go through the same adapter.
- The Anthropic adapter code stays in place, but `anthropic:*` models remain `proposed` in the
  registry, so they cannot be called.
- No new secret was introduced.

## Context

Model calls went through one factory with fallback chains, circuit breakers, retries, metrics and
a per-request token budget. Missing:

- per-tenant model allowlists;
- tenant daily token, cost and rate budgets;
- durable per-tenant cost attribution;
- any rule stopping sensitive context from reaching a model not cleared for it.

## Decision

**One gateway on every call.** Each chat model built by `LlmFactory` carries the `LlmGateway`.
- Its async generate and stream paths call `admit` before the provider request and `account`
  after it, on success and on failure.
- Synchronous calls are refused unless they run inside an already-admitted async call (LangChain's
  thread fallback for models without native async), so there is no bypass.
- A call without a tenant in context is refused.

**Tenant policy** comes from `tenant_settings`, which the application can read but not write:
- `model_policy.allowed_models` narrows the registry-approved models for one tenant. A tenant can
  never widen platform policy.
- `limits.llm_daily_tokens`, `llm_daily_cost_usd` and `llm_requests_per_minute` set the budgets.
- Policies are cached for 30 s. Seeded values: Northwind gets five models, 500k tokens and $5 a
  day; Contoso gets EURI only, 200k tokens and $2 a day.

**Budgets.**
- Day counters (UTC) and minute counters live in Redis. A missing day counter is rebuilt from the
  ledger first, so a Redis restart never resets a tenant's spend.
- Refusals raise `ModelNotAllowed`, `QuotaExceeded` (429, with `Retry-After` at midnight) or
  `RateLimited`. Fallback chains then try the next model, and callers keep their deterministic
  answers (extractive RAG, deterministic narrative).

**Cost attribution** (`llm_usage`: tenant-scoped RLS, append-only for the application). One row
per call records:
- tenant, user, request, model and purpose;
- tokens in and out, estimated cost, latency and outcome.

No prompt or completion text is stored. `GET /api/v1/governance/usage` (`governance:read`) shows
the tenant's calls, tokens and cost by day and by model, alongside its policy.

**Data ceiling** (`src/core/data_ceiling.py`): code that puts tenant data into a prompt declares
the classification it carries.
- RAG answers declare the most sensitive passage provided.
- The LLM re-ranker declares the most sensitive candidate.
- A supervisor run declares the most sensitive classification its caller's role can read, since
  any agent may surface such data.
- The default is `internal`.
- The registry refuses any model whose `max_classification` is lower, so confidential context
  never reaches a model cleared only for internal data. Scopes only rise, and unknown labels fail
  closed.

**Also fixed:** the seed script still recorded new tenants' knowledge base with the old remote
1536-dimension embedding model. It now records the local 384-dimension model, and it sets the
demo tenants' LLM policies on fresh databases.

## Verification

- Unit tests (13):
  - no tenant means no call;
  - a per-tenant allowlist;
  - daily token and cost budgets per tenant;
  - the request rate;
  - counters rebuilt from the ledger;
  - accounting never fails an answer;
  - policy parsing;
  - every async call is admitted and accounted, and sync calls are refused;
  - the confidential ceiling excludes an internal-only model;
  - ceilings only rise;
  - the role ceiling.
- Integration tests (5), run as the application role:
  - usage is attributed to its own tenant only, and the ledger is append-only;
  - tenant policies cannot be written;
  - policies are read in their own tenant's scope;
  - the daily totals add up.
- Live on EURI, 6/6:
  - the Northwind answer was an LLM answer, recorded as `euri:gpt-4.1-mini`, purpose `answer`,
    573 tokens, $0.000325, with tenant and request;
  - the usage endpoint showed the call and the policy;
  - with Contoso capped at 1 token a day, its call was refused before the provider and the user got
    a governed fallback, while Northwind was unaffected;
  - the limit was then restored.

## Consequences and limits

- Costs are estimates from list prices (`PRICING_PER_MTOK`). Models without a price count as 0;
  reconciling with provider invoices is a reporting task.
- Budgets are checked before a call and counted after it, so concurrent calls can exceed a budget
  by up to one call's tokens each.
- Embeddings and the cross-encoder run locally (no provider cost) and are governed by the registry
  (ADR-047). They are not written to the ledger.
- Changing a tenant's policy is an operator action (admin SQL or a future governance console). The
  application can only read it.
