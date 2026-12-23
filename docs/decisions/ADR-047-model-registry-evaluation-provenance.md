# ADR-047 — Model registry, evaluation evidence and supply-chain provenance

**Status:** accepted (Phase 9, 2026-12-23) · **Relates to:** ADR-046, owner decision D5,
`CLAUDE.md` capabilities 8, 17 and 19, MT-13 (Phase 9)

## Context

Models were whatever `.env` listed, and nothing recorded which were allowed, who approved them,
or what evidence supported that. Evaluation results were JSON files and MLflow runs with no link
to the prompts, dataset or code that produced them. Prompts changed silently. There was no SBOM
and no vulnerability scan.

## Decision

**Model registry** (`model_registry`, migration `20261222000700`): provider, model, version,
purposes (`answer`, `agent`, `judge`, `embedding`, `reranker`), hosting (`local` | `external`),
the highest data classification the model may receive, owner and status (`proposed`,
`approved`, `suspended`, `retired`). Rules:
- A database constraint requires every approval to name who approved it and when.
- `model_registry_history` records every change with actor, reason and evidence.
- The application role can only read both tables. Changes go through
  `scripts.model_registry` on the admin connection.

**Runtime gate** (fail closed): `ModelRegistry` keeps a snapshot and refreshes it every 15 s
(API and MCP processes).
- The LLM factory keeps only the models approved for the chain's purpose, in chain order. If none
  is approved, the call fails and the deterministic fallbacks answer.
- Embeddings and the cross-encoder are checked before every call. A refused embedding model
  degrades retrieval to keyword search, with a `degraded` notice.
- Until the first load succeeds, every model is refused.
- **Suspension is the model kill switch**: it reaches every process within about 15 s and needs
  no restart.
- `LlmFactory.chat()` stays ungated, for candidate checks (`scripts.check_models`).

**Approval needs evidence.** `approve` accepts only a **passed** evaluation run whose `models`
list contains the model. The run is read in the tenant that recorded it (the platform
evaluation tenant), never across tenants. To produce that evidence for an unapproved model,
`scripts.evaluate --candidate provider:model` treats the registered candidate as approved inside
that one process. Retired and unregistered models cannot be candidates.

**Evaluation runs** (`evaluation_runs`) are append-only for the application and tenant-scoped
under RLS. Each run stores:
- metrics, thresholds, failures and the verdict;
- the models it exercised;
- provenance: prompt versions, the dataset path and SHA-256, git commit (with `-dirty`), lock
  file hashes, key package versions and Python version.

The thresholds live in `evaluation/thresholds.json`, and a suite without thresholds cannot pass.
New metrics:
- **citation validity:** every `[n]` points to a passage that was actually provided;
- **citation source accuracy:** the answer cites the document that holds the answer.

These sit alongside the existing Recall@k, MRR, nDCG, context precision and recall,
faithfulness, answer relevancy, refusal accuracy and the LLM judge.

**Prompt provenance** (`src/governance/prompts.py`): the eight system prompts and templates are
named, hashed and versioned in `evaluation/prompts.lock.json`. A test fails if a prompt changes
without `scripts.prompts --bump`. The agent prompt became the named template
`AGENT_SYSTEM_TEMPLATE`, and the judge prompt moved into `src/evaluation`.

**Supply chain** (`scripts.supply_chain`, output in the git-ignored `provenance/`):
- CycloneDX SBOMs: backend from `uv.lock`, frontend from `npm sbom`;
- `pip-audit` and `npm audit` (dev tools included);
- compose images with their digests;
- the registry, with Hugging Face revisions of local models;
- prompt versions.

It exits non-zero when anything needs review. A unit test pins every locked package to PyPI or the
PyTorch CPU index and refuses a denylist.

**Read API** (`governance:read`: admin and compliance officer; policy `2026.12.23-1`):
`GET /api/v1/governance/models` (registry and prompt versions) and
`GET /api/v1/governance/evaluations` (this tenant's runs only).

## Baseline

The seven models already in use were approved by the migration as `baseline (ADR-047)` without
evaluation evidence, so behaviour did not change: five external chat models and the two local
models. `claude-sonnet-5-5` and `claude-haiku-5-5` are registered as `proposed` for Phase 11.

## Supply-chain findings (first scan, 2026-12-23)

- 125 backend advisories across 14 packages, and 1 frontend advisory (`semver`) plus dev-tool
  advisories (critical `cross-spawn`). Upgraded within compatible ranges: certifi, filelock,
  gitpython, langgraph-checkpoint(-postgres) 3.1.3, mlflow-skinny, opentelemetry, pillow 13,
  pyasn1, pypdf 7.4.2, setuptools, sqlparse, transformers 5.27.1 (with sentence-transformers
  6.3.0 and huggingface-hub 2.8.0), and the frontend lock. All tests pass after the upgrades,
  and retrieval quality is unchanged (Recall@5 1.0, MRR 0.958).
- **Refused: `meteorjson`.** `langgraph-checkpoint-postgres` 3.3.0 and `langgraph-sdk` 0.4.x
  add a new dependency `meteorjson`. It was published on 2026-12-09 with exactly `orjson`'s
  version number, which is a typosquat and dependency-confusion pattern. It was not installed.
  Instead:
  - `langgraph-checkpoint-postgres` is capped at `<3.2` in `pyproject.toml`;
  - `meteorjson` is on the lock denylist, so the test fails if it ever appears;
  - the owner must review the package before it can be accepted.
- **Accepted pending fixes**, to be reviewed at each scan:
  - `langgraph-sdk` 0.3.15 (PYSEC-2026-4240): the fix needs `langgraph` ≥ 1.3, which requires
    `meteorjson`, and 0.4.4 is incompatible;
  - `lightgbm` 4.7.0, `orjson` 3.13.0 and `pillow` 13.0.0 (CVE-2026-137940): no fixed release
    yet.

## Verification

- Unit tests:
  - the gate: 22 tests (denial reasons, unloaded registry, chain order and fallback after
    suspension, embeddings and re-ranker refused before work, candidate copies, route
    permissions);
  - prompt lock, provenance, thresholds and citation metrics;
  - lock-file guards.
- Integration tests (6), run as the application role:
  - the registry is read-only, evaluation runs are append-only and tenant-isolated, and a run
    cannot be recorded for another tenant;
  - as the operator, approval refuses missing, failed or unrelated evidence, accepts a passed
    run covering the model, and records the history.
- Live checks:
  - a recorded retrieval evaluation passed (Recall@5 1.0);
  - kill-switch drill: suspending the embedding model made retrieval degrade to keyword search,
    and re-approval needed the passed run as evidence;
  - governance endpoints: 200 for compliance, 403 for the analyst;
  - a grounded RAG answer came from the LLM through the gated chain;
  - Rego 35/35, policy parity OK after reloading OPA.

## Consequences and limits

- Baseline approvals carry no evaluation evidence. Each should be re-approved with a passed
  `scripts.evaluate --answers --judge` run when quota allows; it is an open item for the risk
  register (Phase 15).
- External baseline models keep `max_classification = confidential`, which is today's behaviour.
  Enforcing the ceiling per request (for example, keeping restricted context away from external
  models) belongs to the LLM Gateway in Phase 11, together with tenant allowlists and quotas.
- Registry changes are operator CLI actions. An approval workflow in the UI (with
  separation of duties) comes with the governance console.
- `pip-audit` reports no severity, so every backend finding counts as needing review.
- Image digests are recorded only for images pulled locally. Pinning compose images by digest is
  done with the deployment work in Phase 18.
