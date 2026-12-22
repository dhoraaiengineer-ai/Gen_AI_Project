# ADR-039 — Evolve FinAgent into Auronexa GovernAI

**Status:** accepted (owner, 2026-12-21) · **Supersedes:** the working agreement in
`docs/legacy/FINAGENT_CLAUDE.md` · **Rollback point:** tag `finagent-baseline`

**Context.** FinAgent (finance multi-agent platform, ADR-001…038) is being evolved into
**Auronexa GovernAI — Enterprise Agentic RAG & AI Governance Platform**. The new project
instructions (`CLAUDE.md`, multi-tenant edition) differ from FinAgent on identity (Keycloak, not
Supabase Auth), policy (OPA), secrets (Vault), storage (Supabase Storage), the local runtime
(Supabase CLI), the LLM provider (Anthropic via one LLM Gateway), frontend tooling and cloud
(Azure, not AWS). The pre-migration assessment found the decisions below open; the owner accepted
every recommendation.

**Decision.**

| # | Question | Decision | Reason |
|---|---|---|---|
| D0 | Which instructions govern? | The Auronexa `CLAUDE.md` replaces FinAgent's. The old file is kept at `docs/legacy/FINAGENT_CLAUDE.md` for its pitfalls only. Phases need explicit owner approval; the old "work without stopping" rule no longer applies. | The two files conflicted on approval gates. |
| D1 | Evolve in place or start a new repository? | In place, on branch `auronexa/migration`, from tag `finagent-baseline`. Keep the `backend/src/` layout; new modules (`identity/`, `policies/`, `llm_gateway/`, …) go under `src/` instead of the recommended `backend/app/`. | Keeps 258 working tests and history; avoids a big-bang move. |
| D2 | Frontend: Next.js or React + Vite? | React + TypeScript + Vite, migrated in Phase 16, reusing components, presenters and types. | Required by `CLAUDE.md` §2. |
| D3 | Migration source of truth? | Supabase migrations (`supabase/migrations/`), starting from an SQL baseline generated from Alembic head and verified by schema diff; Alembic then retired. | `CLAUDE.md` §2.1 and §11. |
| D4 | Finance domain (portfolio, risk, fraud, market, ML)? | Kept as an optional domain pack behind the agent registry. Nothing is deleted; removal is a later, separate decision. | Preserves tested functionality while the platform becomes domain-neutral. |
| D5 | Embeddings (Anthropic offers none)? | A local `sentence-transformers` model by default, so document text stays on the machine; Azure OpenAI embeddings at Phase 18. A new model means a new vector collection and re-ingestion (embeddings are never mixed). | Data minimisation; no extra external provider. |
| D6 | Azure compute? | Azure Container Apps first (per `CLAUDE.md`), designed so AKS remains possible later. | Lower operating cost; AKS only if requirements justify it. |
| D7 | Azure AI Foundry? | In scope as an LLM Gateway adapter next to Azure OpenAI, at Phase 18. | Requested by the owner; same gateway contract. |
| D8 | Rollback point? | Baseline commit on `main`, tagged `finagent-baseline`, before any change. | The repository had no commits. |

**Amendment (owner, 2026-12-22) — continuous execution.** The owner instructed: "don't ask again
and again, finish all the phases; in between ask me if you need anything from my end." Phases
therefore run back-to-back without a plan-approval stop, each ending with tests, a commit, a push
to `origin/auronexa/migration` and a one-line status. This overrides the per-phase approval gate in
`CLAUDE.md` §8 for this project. Still requiring the owner: anything they must provide (API keys,
administrator prompts, account actions), billable cloud resources (Phase 18), quota-heavy live
LLM runs, and destructive actions outside the local development stack.

**Consequences.**
- `main` stays the unchanged FinAgent; all migration work happens on `auronexa/migration`.
- AWS Terraform, Kubernetes manifests, Supabase Auth, the Compose Postgres service and the
  EURI/Gemini/Groq/Jev/Tavily providers stay in place until the phase that replaces them, and are
  removed only with approval.
- The security risks found in the assessment (backend RLS bypass, MCP `_meta` trust, tenant status
  unchecked, fail-open audit, and others) are scheduled in the phase plan, starting with Phase 1's
  threat model.
- Git commits use the existing local identity; before pushing to GitHub, that e-mail must be
  verified on the GitHub account or the repository identity changed.
