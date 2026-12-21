# Auronexa GovernAI --- Claude Code Project Instructions

**Product:** Auronexa GovernAI\
**Full title:** Enterprise Agentic RAG & AI Governance Platform\
**Repository:** `auronexa-governai`

Read this file before making changes. Implement one approved phase at a
time. Do not proceed to the next phase without explicit user approval.

## 1. Mission

Build an enterprise platform where employees can upload and search
approved documents, ask questions, generate reports, and use approved AI
agents. Every identity, retrieval, model call, memory operation,
protocol interaction, and tool execution must be governed, authorized,
observable, and auditable.

Develop locally first using Docker-based infrastructure and the
Anthropic Claude API. Migrate to Microsoft Azure only after local
functionality, governance controls, and security tests pass.

**Important:** Claude Code is the development assistant. The application
uses its own server-side Anthropic API key at runtime. Claude Code
authentication is not the application's runtime authentication.

## 2. Architecture and technology stack

  -----------------------------------------------------------------------
  Area                    Local implementation    Future Azure direction
  ----------------------- ----------------------- -----------------------
  Backend                 Python 3.12, FastAPI    Azure Container Apps

  Frontend                React, TypeScript, Vite Azure Static Web Apps
                                                  or Container Apps

  Agent orchestration     LangGraph               LangGraph hosted on
                                                  Azure

  RAG                     LangChain where useful  Same
                          plus explicit           
                          application services    

  Runtime LLM             Anthropic Claude API    Azure OpenAI or
                          through LLM Gateway     approved Azure model
                                                  endpoint

  Human identity          Keycloak, OIDC          Microsoft Entra ID
                          Authorization Code +    
                          PKCE                    

  Policy                  Open Policy Agent       OPA or approved
                          (OPA), Rego             Azure-compatible policy
                                                  design

  Database                Supabase PostgreSQL     Azure Database for
                                                  PostgreSQL

  Vector search           PostgreSQL `pgvector`   PostgreSQL `pgvector`

  Document storage        Supabase Storage        Azure Blob Storage

  Local Supabase runtime  Supabase CLI-managed    Not required in target
                          Docker stack            Azure architecture

  Secrets                 HashiCorp Vault         Azure Key Vault +
                                                  Managed Identity

  Cache                   Redis                   Azure Managed Redis or
                                                  approved alternative

  Telemetry               OpenTelemetry,          Azure Monitor and
                          Prometheus, Grafana,    Application Insights
                          Jaeger                  

  Protocols               MCP and A2A with        Same, subject to
                          identity and            deployment review
                          authorization           

  Local infrastructure    Docker, Docker Compose  Azure Container Apps
                          for supporting services 

  CI/CD and IaC           GitHub Actions; local   GitHub Actions; Bicep
                          configuration           
  -----------------------------------------------------------------------

### 2.1 Supabase design decisions

Use Supabase for the local development database and document storage:

-   Supabase PostgreSQL is the authoritative application database.
-   Enable PostgreSQL `pgvector` for embeddings and vector similarity
    search.
-   Supabase Storage stores uploaded source documents and generated
    artifacts.
-   Use Supabase CLI to run the local Supabase development stack in
    Docker.
-   Keep all schema changes in version-controlled Supabase migrations.
-   FastAPI is the trusted application boundary. Route protected
    application data operations through FastAPI.
-   Use the Supabase Storage API from the trusted backend for document
    operations.
-   Use a server-side database connection from FastAPI for application
    data access.
-   Keep service-role keys, database credentials, and other privileged
    credentials server-side only.
-   Never expose service-role keys or database credentials to
    React/browser code.
-   Use **Keycloak as the only human identity provider** in the initial
    design. Do not integrate Supabase Auth as a second human identity
    system.
-   Do not assume Supabase Auth is disabled at infrastructure level;
    simply do not use it for application authentication or
    authorization.
-   Validate Keycloak tokens server-side and establish trusted user and
    tenant context. Never trust browser-supplied tenant IDs, roles, or
    agent identities.
-   Apply PostgreSQL Row-Level Security (RLS) as defense in depth where
    appropriate. Design and test the backend connection strategy
    carefully so it does not unintentionally bypass RLS.
-   Do not use direct browser-to-database access for protected
    enterprise data in the initial architecture.
-   Keep database and storage interfaces abstract enough to support
    later migration to Azure Database for PostgreSQL and Azure Blob
    Storage.

### 2.2 Supabase local setup

Prerequisites: - Docker Desktop or compatible Docker Engine. - Node.js
20 or later. - Adequate local resources for the full Supabase stack;
consult current Supabase documentation for recommended memory. -
Supabase CLI installed as a project development dependency.

From the repository root:

``` bash
npm install --save-dev supabase
npx supabase init
npx supabase start
npx supabase status
```

Use the actual URLs, ports, keys, and database connection details
printed by `npx supabase status`. Do not guess passwords or hard-code
assumed connection strings.

Supabase Studio is commonly available locally at
`http://localhost:54323`; verify the actual URL in CLI output.

Useful commands:

``` bash
npx supabase start
npx supabase status
npx supabase stop
npx supabase db reset
npx supabase migration new <migration_name>
```

`supabase db reset` can reset local development data. Use it only
against the local development stack and only after understanding the
impact. Never run destructive commands against shared, staging, or
production environments without explicit approval and a verified
recovery plan.

The Supabase CLI manages its own local service containers. Do not create
duplicate PostgreSQL or MinIO services when Supabase already provides
the database and Storage. Run supporting services such as Keycloak, OPA,
Vault, Redis, and telemetry separately using Docker Compose. Plan port
allocation and networking deliberately; do not assume CLI-managed
Supabase containers automatically join the application's Compose
network.

The local Supabase stack is for development and testing, not
production-hardened. Do not expose it to untrusted networks.

### 2.3 Azure migration mapping

-   Supabase PostgreSQL → Azure Database for PostgreSQL.
-   Supabase Storage → Azure Blob Storage.
-   Keycloak → Microsoft Entra ID, after deliberate mapping of roles,
    groups, claims, and authorization requirements.
-   Vault → Azure Key Vault and Managed Identity.
-   Local containers → Azure Container Apps and supporting Azure
    services.
-   Local telemetry → Azure Monitor / Application Insights.

Migration is not a one-click provider swap. Plan and test schema, data,
indexes, pgvector support, RLS policies, object metadata, storage paths,
access patterns, identity claims, networking, secrets, and monitoring.

## 3. Product principles and security non-negotiables

1.  Build and validate locally before provisioning Azure.
2.  Implement one approved phase at a time.
3.  Default to deny for protected operations.
4.  Route every model call through the LLM Gateway.
5.  Never let an LLM authorize itself or approve its own actions.
6.  Enforce document and tenant authorization before retrieved content
    reaches the model.
7.  Re-authorize sensitive actions immediately before execution.
8.  Treat uploaded documents, retrieved text, model output, and tool
    output as untrusted.
9.  Audit meaningful governance events without logging secrets or
    unnecessary personal data.
10. Never place secrets in prompts, logs, memory, frontend bundles,
    source control, or reports.
11. Fail closed when identity, policy, or required security services are
    unavailable.
12. Do not claim regulatory certification merely because controls exist.
13. Do not weaken controls or disable tests to make a build pass.
14. Do not provision billable cloud resources without explicit approval.

## 4. Twenty governance capabilities

These are lifecycle and cross-cutting controls. They are not a single
linear checklist; enforce them at the relevant boundaries throughout
every request.

### Lifecycle domains 1--13

1.  **IAM Governance:** Validate token signature, issuer, audience,
    expiry, and required claims. Establish trusted identity context and
    session controls.
2.  **Human Identity Governance:** Keycloak OIDC Authorization Code +
    PKCE, SSO, MFA integration, employee lifecycle, role/group mapping,
    and session revocation.
3.  **Agent Identity Governance:** Agent registry, distinct identities,
    owner, purpose, scoped credentials, delegation, expiry, revocation,
    and capability restrictions.
4.  **Policy Governance:** OPA/Rego policy decision point (PDP),
    application policy enforcement points (PEPs), versioned policy
    bundles, tests, audit, default deny, and fail-closed behavior.
5.  **Authorization Governance:** RBAC/ABAC; tenant, user, document,
    resource, row, agent, and tool authorization; re-authorization
    before sensitive execution; RLS as defense in depth.
6.  **Secrets Governance:** Vault, least privilege, scoped access,
    rotation, expiry, revocation, and no secrets in
    prompts/logs/memory/frontend.
7.  **Data Governance:** Public/Internal/Confidential/Restricted
    classification, PII detection and masking, minimization,
    document-level authorization, tenant isolation, RLS, provenance, and
    lineage.
8.  **Model Evaluation Governance:** Model/provider registry, approval
    and versioning; RAGAS or custom evaluation for retrieval
    precision/recall, context relevance, faithfulness, answer relevance,
    and citation correctness.
9.  **Agent Runtime Governance:** LangGraph workflows, secure
    checkpoints, execution budgets, timeouts, bounded retries, maximum
    iterations, cancellation, and kill switch.
10. **LLM Gateway Governance:** All model calls through one gateway;
    provider/model allowlists, Anthropic adapter initially, Azure OpenAI
    adapter later, token/rate/cost budgets, retention, data
    minimization, and no key exposure.
11. **Memory Governance:** Session, conversation, user, and agent
    memory; authorization on every read/write; tenant isolation,
    classification, expiry, deletion, and provenance.
12. **Protocol Governance:** MCP/A2A peer identity, schema validation,
    capability restrictions, tool authorization, timeouts, untrusted
    response handling, and audit.
13. **AI Safety Governance:** Input/output validation, direct/indirect
    prompt-injection defense, PII leakage prevention, tool argument and
    SQL safety, citations, refusal, and escalation.

### Cross-cutting capabilities 14--20

14. **Audit, Accountability & Compliance:** Audit identity, policy,
    authorization, data, model, agent, tool, approval, and incident
    events. Include correlation/trace IDs, integrity, and redaction.
15. **Human Oversight & Approval:** Configurable approval checkpoints
    for high-risk actions; authorized approver;
    approve/reject/expire/escalate/pause/resume/cancel; prevent
    self-approval.
16. **AI Risk Management:** Risk register with description, affected
    system, owner, likelihood, impact, treatment, status, and review
    date.
17. **AI Supply Chain & Model Provenance:** Provider/model/version,
    prompt/template version, datasets, dependencies, container images,
    build provenance, SBOM, and vulnerability scans.
18. **AI Observability & Operational Governance:** OpenTelemetry;
    latency, errors, tokens, cost, retrieval quality, policy denials,
    safety events, and agent/tool metrics; Prometheus/Grafana/Jaeger
    locally.
19. **Incident Response & Resilience:** Incident severity, agent
    revocation, model disablement, credential revocation, kill switch,
    circuit breakers, bounded retries, recovery, and post-incident
    review.
20. **Privacy & Data Lifecycle Governance:** Purpose limitation,
    minimization, retention, deletion, and export across documents,
    chunks, embeddings, conversations, memory, logs, and evaluation
    datasets.

## 5. Governed request lifecycle

1.  Receive request at FastAPI.
2.  Validate Keycloak token and establish trusted identity and tenant
    context.
3.  Check request-level policy with OPA.
4.  Validate agent identity, status, scope, and capabilities.
5.  Authorize access to the requested collection and documents.
6.  Retrieve only authorized chunks from Supabase PostgreSQL/pgvector.
7.  Apply classification, masking, and privacy controls.
8.  Construct the prompt with untrusted retrieved content clearly
    delimited.
9.  Route model call through the LLM Gateway.
10. Validate model output, citations, and sensitive-data constraints.
11. For tool use, validate schema and capability, then re-authorize
    immediately before execution.
12. Pause for human approval when required by policy.
13. Execute approved tools through controlled adapters.
14. Validate tool output before later model use or user disclosure.
15. Record audit events and telemetry throughout.
16. Return only authorized and validated results.

Never retrieve unauthorized chunks and rely on the model to hide them.
Never execute a sensitive action based only on model-generated
instructions. Never allow a model call to bypass the LLM Gateway. Treat
retrieved documents and tool outputs as untrusted data, not
instructions.

## 6. Recommended repository structure

``` text
auronexa-governai/
├── CLAUDE.md
├── README.md
├── .gitignore
├── .env.example
├── package.json
├── docker-compose.yml              # Supporting services only, not Supabase internals
├── supabase/
│   ├── config.toml
│   ├── migrations/
│   └── seed.sql
├── backend/
│   ├── app/
│   │   ├── api/
│   │   ├── core/
│   │   ├── identity/
│   │   ├── agents/
│   │   ├── policies/
│   │   ├── authorization/
│   │   ├── secrets/
│   │   ├── data_governance/
│   │   ├── ingestion/
│   │   ├── retrieval/
│   │   ├── llm_gateway/
│   │   ├── providers/
│   │   ├── memory/
│   │   ├── protocols/
│   │   ├── safety/
│   │   ├── approvals/
│   │   ├── audit/
│   │   ├── risk/
│   │   ├── observability/
│   │   └── incidents/
│   ├── tests/
│   ├── pyproject.toml
│   └── Dockerfile
├── frontend/
│   ├── src/
│   │   ├── app/
│   │   ├── components/
│   │   ├── features/
│   │   ├── services/
│   │   └── types/
│   ├── tests/
│   └── package.json
├── infrastructure/
│   ├── keycloak/
│   ├── opa/
│   ├── vault/
│   ├── redis/
│   ├── monitoring/
│   └── azure/
│       └── bicep/
├── docs/
│   ├── architecture/
│   ├── threat-model/
│   ├── governance/
│   ├── decisions/
│   └── runbooks/
├── scripts/
└── .github/
    └── workflows/
```

Do not create separate local PostgreSQL or MinIO services when Supabase
local stack provides the required database and Storage.

## 7. Eighteen-phase implementation roadmap

  -----------------------------------------------------------------------
  Phase                   Scope                   Governance capabilities
  ----------------------- ----------------------- -----------------------
  1                       Requirements,           Architecture baseline
                          architecture, threat    
                          model, governance       
                          dependency matrix       

  2                       Supabase CLI local      Local foundation
                          stack plus supporting   
                          Docker services         

  3                       FastAPI, React,         Application foundation
                          migrations, health      
                          checks                  

  4                       Keycloak, IAM context,  1--3
                          agent registry          

  5                       OPA/Rego policy engine  4
                          and tests               

  6                       RBAC/ABAC, tenant       5
                          isolation, resource     
                          authorization, RLS      

  7                       Vault and secret        6
                          lifecycle               

  8                       Document ingestion,     7, 20
                          Supabase Storage,       
                          classification,         
                          masking, privacy,       
                          pgvector                

  9                       Model registry,         8, 17
                          evaluation, provenance  

  10                      LangGraph runtime,      9
                          checkpoints, execution  
                          budgets                 

  11                      LLM Gateway and         10
                          Anthropic Claude        
                          adapter                 

  12                      Governed conversation   11
                          and agent memory        

  13                      MCP/A2A identity,       12
                          policy, schema and tool 
                          controls                

  14                      AI safety, tool         13, 15
                          validation, human       
                          approvals               

  15                      Audit, risk,            14, 16, 18, 19
                          observability,          
                          incidents, resilience   

  16                      Complete RAG            End-to-end product
                          experience, reports,    
                          frontend, integrations  

  17                      Security, adversarial,  Release readiness
                          privacy, performance,   
                          integration and E2E     
                          validation              

  18                      Azure migration, Bicep, Azure readiness
                          CI/CD, deployment and   
                          cloud validation        
  -----------------------------------------------------------------------

### Phase 1 deliverables

-   Functional and non-functional requirements.
-   System context and component architecture.
-   Data-flow diagram, request lifecycle, and trust boundaries.
-   Threat model.
-   Mapping of all 20 governance capabilities to services and
    enforcement points.
-   Identity and authorization design.
-   Supabase local topology and supporting-service design.
-   Data classification and retention assumptions.
-   API/database boundary proposal.
-   Risks, open questions, architecture decisions, and acceptance
    criteria.

Do not implement the whole product during Phase 1.

## 8. Claude Code working protocol

For every phase:

### Step 1 --- Inspect

Inspect the repository, files, dependencies, tests, and git state. Read
this file and relevant documentation. Do not overwrite existing work
without understanding it.

### Step 2 --- Plan before coding

Present the phase objective, scope/exclusions, files to create or
modify, dependencies and reasons, database/API changes, security/privacy
implications, test plan, acceptance criteria, risks, and assumptions.

Wait for approval before broad implementation, destructive operations,
external account changes, cloud provisioning, or irreversible
migrations.

### Step 3 --- Implement narrowly

Implement only the approved phase. Keep modules cohesive, changes
reviewable, and tests alongside code. Do not add unrelated features.

### Step 4 --- Validate

Run applicable formatting, lint, type checks, unit tests, integration
tests, OPA policy tests, security/authorization tests, migration checks,
and builds. Report actual command results. Never claim a test passed
unless it was run. Never remove or disable tests to hide failures.

### Step 5 --- Security review

Review broken access control, tenant isolation, secret leakage, prompt
injection, unsafe tool use, unauthorized retrieval, RLS bypass, storage
object access, audit completeness, excessive logging, unbounded
retries/loops/cost, and MCP/A2A validation.

### Step 6 --- Document and report

Update documentation and report: 1. What was implemented. 2. Files
created/modified. 3. Dependencies added. 4. Commands run. 5. Actual test
results. 6. Security controls implemented and tested. 7. Known
limitations and unresolved risks. 8. Manual validation required from the
user. 9. Prerequisites for the next phase.

Stop and wait for explicit approval before proceeding.

## 9. Reusable prompt for each phase

``` text
Read CLAUDE.md completely before doing any work.

We are implementing Phase <PHASE_NUMBER>: <PHASE_NAME>.

First inspect the current repository and report its state. Then provide an implementation plan covering:
- scope and exclusions
- files to create or modify
- dependencies and reasons
- API/database/migration changes
- security, identity, authorization, privacy and audit implications
- tests and acceptance criteria
- risks and assumptions

Do not modify files yet. Wait for my approval of the plan.

After I approve, implement only this phase. Do not start future phases. Run relevant tests and report actual results. Do not weaken security controls, remove tests, or claim success without evidence. Update documentation and provide the phase completion report required by CLAUDE.md.
```

## 10. Environment variables and secret handling

Create `.env.example` with variable names and safe placeholders only.
Keep actual values in an ignored local `.env` file or Vault.

Example server-side variable names:

``` dotenv
APP_ENV=local
APP_NAME=Auronexa GovernAI

ANTHROPIC_API_KEY=
LLM_PROVIDER=anthropic
LLM_MODEL=

KEYCLOAK_ISSUER_URL=
KEYCLOAK_CLIENT_ID=
KEYCLOAK_CLIENT_SECRET=

OPA_URL=
VAULT_ADDR=
VAULT_TOKEN=

SUPABASE_URL=http://127.0.0.1:54321
SUPABASE_ANON_KEY=
SUPABASE_SERVICE_ROLE_KEY=
DATABASE_URL=
SUPABASE_STORAGE_BUCKET=documents

REDIS_URL=
OTEL_EXPORTER_OTLP_ENDPOINT=
```

Use actual local Supabase CLI output for connection details and keys.
Include a service-role key only if a specific trusted backend operation
requires it. Never expose it, database credentials, Vault tokens, or the
Anthropic key to the browser. Do not commit `.env`, credentials, tokens,
certificates, or private keys. Validate required environment variables
at startup and fail safely when required configuration is missing.

## 11. Database, RAG, and storage requirements

-   Supabase migrations are the version-controlled source of truth for
    schema changes.
-   Enable `vector` through a migration after verifying local support.
-   Define explicit schemas, constraints, indexes, foreign keys, and
    tenant relationships.
-   Each chunk must retain document ID, tenant, classification, source,
    version, and provenance metadata.
-   Apply authorization filters before content is passed to the LLM.
-   Test cross-tenant and unauthorized retrieval denial.
-   Store source files in private Storage buckets by default.
-   Use backend-controlled upload/download flows and short-lived signed
    URLs only where appropriate.
-   Validate file type, size, content, malware-scan status, and
    extraction limits.
-   Track document versions, deletion, and derived chunks/embeddings.
-   Object storage paths are not authorization.
-   Test both fresh database setup and upgrades from previous
    migrations.

## 12. API, frontend, and agent security

-   FastAPI is the trusted application boundary.
-   Validate identity tokens server-side.
-   Enforce authorization in backend services, not only React route
    guards.
-   Use secure CORS, CSRF protections where applicable, input
    validation, rate limits, and safe error responses.
-   Never return internal prompts, secrets, policy internals, raw stack
    traces, or unauthorized metadata.
-   The frontend is never the enforcement authority.
-   Never put privileged Supabase keys or database credentials into Vite
    environment variables.
-   Keep audit/security events separate from ordinary application logs.
-   All model calls use the LLM Gateway and provider adapters.
-   Set token, time, cost, retry, and iteration budgets.
-   Validate structured tool arguments server-side and enforce explicit
    capability grants.
-   Re-authorize before every sensitive tool call.
-   Never allow arbitrary SQL generated by a model; use parameterized
    queries and controlled query interfaces.
-   Require citations/source references for grounded RAG answers.
-   Distinguish retrieved evidence from model-generated interpretation.
-   Defend against indirect prompt injection in retrieved documents.
-   Keep memory access scoped, authorized, and auditable.

## 13. Minimum testing acceptance criteria

Build tests for: - Invalid, expired, wrong-issuer, and wrong-audience
identity tokens. - Missing identity or tenant context. - RBAC/ABAC allow
and deny cases. - Cross-tenant database and vector retrieval
isolation. - Supabase Storage unauthorized object access. - RLS behavior
under the actual backend connection strategy. - OPA unavailable and
policy-deny behavior. - Vault unavailable and secret access failures. -
LLM Gateway provider allowlist and budget enforcement. - Model timeout,
retry limit, and provider failure. - Prompt injection in user input and
retrieved documents. - Tool schema validation and unauthorized tool
invocation. - Human approval required, rejected, expired, and approved
flows. - Agent revocation and kill switch. - Audit completeness and
secret redaction. - Memory authorization, expiry, and deletion. - Data
deletion across source documents, chunks, embeddings, and derived
artifacts. - MCP/A2A peer authentication and malformed messages. -
End-to-end authorized and unauthorized user flows.

## 14. Operations and governance quality

-   Give every request a correlation ID and trace context.
-   Audit records should capture actor, tenant, action, resource,
    decision, policy version, timestamp, and outcome where appropriate.
-   Do not store full prompts or document contents in telemetry by
    default.
-   Define retention and access policies for logs and traces.
-   Provide health/readiness endpoints that do not reveal secrets.
-   Add safe shutdown, timeouts, circuit breakers, and bounded retries.
-   Document backup, restore, incident response, key rotation, and
    recovery.
-   Maintain an explicit risk register and architecture decision
    records.

## 15. Azure migration exit criteria

Do not start Azure migration until local functionality is complete for
the agreed scope, governance controls are implemented and tested,
tenant/document isolation passes, security/adversarial tests are
reviewed, secrets are not embedded in code/images, migrations are
repeatable, storage migration is documented, provider abstraction
supports the target Azure model, CI/CD and IaC are reviewed, and
backup/restore/monitoring/incident/rollback plans exist.

For Azure: - Use Bicep for repeatable infrastructure. - Use Managed
Identity where supported. - Store secrets in Azure Key Vault. - Use
private networking and least privilege. - Configure PostgreSQL,
pgvector, backups, encryption, and network access. - Migrate Supabase
Storage objects and metadata to Blob Storage. - Map Keycloak
roles/groups/claims to Entra ID deliberately. - Revalidate RLS and
application authorization in Azure. - Run the full test suite against
the deployed environment. - Obtain explicit approval before provisioning
or modifying billable cloud resources.

## 16. Definition of done

A phase is complete only when its approved scope is implemented,
relevant tests have been run and reported accurately,
security/governance implications are addressed, documentation is
updated, limitations and risks are disclosed, and the user has received
the completion report.

A local app that runs is not automatically production-ready. Production
readiness also requires security review, operational controls, recovery
testing, privacy review, performance validation, and deployment-specific
approval.

## 17. First Claude Code instruction --- Phase 1

``` text
Read CLAUDE.md completely.

We are starting Phase 1 only: Requirements, Architecture, Threat Model, and Governance Mapping for Auronexa GovernAI.

Inspect the repository and identify what already exists. Do not overwrite or delete existing files.

Prepare a detailed Phase 1 plan and then, after my approval, create the architecture and planning documents. Include:
1. System context and component architecture.
2. Request lifecycle and trust-boundary data-flow.
3. Threat model covering identity, agents, RAG, vector retrieval, Supabase Storage, LLM Gateway, tools, MCP/A2A, memory, and tenant isolation.
4. Mapping all 20 governance capabilities to services and enforcement points.
5. Supabase local topology using Supabase CLI for PostgreSQL, pgvector, and Storage.
6. Keycloak as the human identity provider; do not use Supabase Auth as a second identity provider.
7. Supporting local services: OPA, Vault, Redis, and observability.
8. Azure target mapping and migration risks.
9. Functional/non-functional requirements and acceptance criteria.
10. Risks, assumptions, decisions, and open questions.

Do not provision Azure resources. Do not start Phase 2. First present the plan and wait for my approval.
```

------------------------------------------------------------------------

# Multi-Tenant Architecture --- Mandatory Project Requirement

**Auronexa GovernAI is multi-tenant-first.** Tenant isolation must be
designed into identity, APIs, agents, retrieval, storage, memory,
workflows, audit, caching, and operations from the first implementation
phase. Do not build a single-tenant application and defer tenant
isolation until later.

## MT-1. Initial tenancy model

Start with a **shared application / shared Supabase PostgreSQL
architecture with strict logical tenant isolation**:

-   One shared FastAPI application and frontend deployment.
-   One shared Supabase PostgreSQL database with tenant-owned rows
    carrying `tenant_id`.
-   Shared `pgvector` index infrastructure with mandatory tenant and
    authorization filters applied before retrieval results can be
    returned.
-   Supabase Storage private buckets and tenant-scoped object
    paths/policies.
-   Shared Keycloak realm initially, with tenant membership and roles
    represented through validated identity claims and/or server-side
    membership records. Do not assume a Keycloak group name alone is
    sufficient proof of tenant authorization.
-   Tenant-aware OPA policies, agent registry, memory, LangGraph state,
    Redis keys, LLM Gateway budgets, audit records, and reporting.
-   Support a future dedicated-database or dedicated-deployment model
    for customers requiring stronger isolation.

The shared model is the initial implementation choice, not a claim that
every enterprise customer must share infrastructure forever.

## MT-2. Tenant identity and trusted context

Create a tenant lifecycle and membership model. At minimum, plan
entities equivalent to:

-   `tenants`: tenant ID, display name, status, plan/configuration,
    created/updated timestamps.
-   `users`: application user mapping to the validated identity-provider
    subject.
-   `tenant_memberships`: user-to-tenant membership, status, role
    references, and lifecycle timestamps.
-   `tenant_roles` / role assignments where needed.
-   `agents`: tenant ownership or explicitly approved platform-level
    scope.
-   `tenant_settings`: tenant-specific approved configuration, limits,
    retention, and model policy.

Requirements:

1.  Validate Keycloak token signature, issuer, audience, expiry, and
    required claims.
2.  Resolve the active tenant from a trusted membership record and/or
    validated, governed claims.
3.  Verify that the authenticated user is an active member of that
    tenant.
4.  Establish an immutable request-scoped tenant context in backend
    middleware/dependencies.
5.  Never trust `tenant_id`, role, user ID, or agent ID supplied by the
    browser without server-side validation.
6.  For users belonging to multiple tenants, require an explicit tenant
    selection and verify membership on every request; do not silently
    infer an active tenant.
7.  Define tenant suspension, offboarding, membership revocation, and
    tenant deletion workflows.
8.  Include tenant context in authorization and audit decisions without
    leaking one tenant's existence or metadata to another.

A token's tenant claim is not automatically authoritative. Define and
document the source of truth and how membership changes and revocations
take effect.

## MT-3. Tenant-aware authorization

-   Use OPA as the policy decision point and backend PEPs to enforce
    decisions.
-   Include tenant, subject, roles, resource, action, agent identity,
    data classification, and context in policy input as appropriate.
-   Enforce tenant boundary checks in every service, repository, storage
    adapter, retrieval operation, memory operation, and tool adapter.
-   Default deny when tenant context is absent, invalid, suspended, or
    not authorized.
-   Re-authorize immediately before sensitive operations.
-   Do not allow an agent to select or change its own tenant scope.
-   Platform-level administrators and support operators must use
    explicit, audited, least-privilege cross-tenant access workflows. No
    implicit global access.

## MT-4. Supabase PostgreSQL and RLS

-   Add `tenant_id` to every tenant-owned table, including documents,
    document chunks, embeddings, conversations, messages, memory
    records, agent runs, tool executions, approvals, reports, and
    tenant-specific configuration.
-   Use foreign keys and composite constraints where appropriate to
    prevent relationships across tenants.
-   Create indexes that support tenant-filtered access patterns.
    Evaluate composite indexes such as `(tenant_id, created_at)` and
    retrieval metadata indexes based on query plans.
-   Enable PostgreSQL Row-Level Security on tenant-owned tables.
-   Write explicit `USING` and `WITH CHECK` policies for tenant
    isolation and permitted operations.
-   Test SELECT, INSERT, UPDATE, and DELETE isolation, including
    attempts to change a row's `tenant_id`.
-   Do not assume RLS protects requests if the backend connects using a
    database role that bypasses RLS. Inspect the actual Supabase
    connection role and design a safe request-context strategy.
-   Never set tenant context from untrusted browser input. Establish it
    only after authentication and membership validation.
-   Use parameterized SQL and repository/service methods that require
    trusted tenant context.
-   Include negative tests proving Tenant A cannot read, update, delete,
    or infer Tenant B's records.
-   Avoid privileged database connections for ordinary user-scoped
    queries unless a reviewed design safely enforces equivalent tenant
    checks.

Illustrative schema pattern only; Claude Code must design complete
migrations and policies before implementation:

``` sql
CREATE TABLE public.tenants (
    id uuid PRIMARY KEY,
    name text NOT NULL,
    status text NOT NULL DEFAULT 'active',
    created_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE public.documents (
    id uuid PRIMARY KEY,
    tenant_id uuid NOT NULL REFERENCES public.tenants(id),
    name text NOT NULL,
    storage_path text NOT NULL,
    classification text NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (tenant_id, id)
);

CREATE INDEX documents_tenant_created_idx
    ON public.documents (tenant_id, created_at DESC);
```

Do not copy this example blindly. Define tenant-aware constraints,
grants, roles, and RLS policies based on the selected backend connection
model.

## MT-5. Tenant-isolated RAG and vector retrieval

-   Every document, chunk, embedding, and retrieval metadata record must
    be tenant-associated.
-   Derive tenant scope from the trusted request context.
-   Apply tenant and document-level authorization filters in the
    database query before ranking/returning chunks.
-   Do not retrieve globally and filter only after results reach
    application code or the LLM.
-   Combine tenant filtering with classification, user permissions,
    collection permissions, and document ACLs.
-   Test vector search, keyword search, hybrid search, reranking,
    citations, and cached retrieval for cross-tenant leakage.
-   Ensure citation URLs and source metadata are only generated for
    documents the requester may access.
-   Consider database partitioning or dedicated vector infrastructure
    only when scale or isolation requirements justify it; do not add
    complexity without measurements.

## MT-6. Tenant-isolated Supabase Storage

-   Use private buckets by default.
-   Use a tenant-scoped object key convention, for example
    `tenant/<tenant-id>/documents/<document-id>/<version>/source`.
-   Treat the object path as a locator, not as authorization.
-   Validate tenant membership and document permission in the backend
    before upload, download, delete, or signed-URL creation.
-   Configure and test Storage policies for the chosen access pattern.
-   Do not expose service-role credentials to the frontend.
-   Prevent object overwrite, path traversal, and cross-tenant object
    access.
-   Keep file metadata in tenant-scoped database records and reconcile
    database/object lifecycle.
-   Test that guessed object IDs and paths cannot disclose another
    tenant's files.

## MT-7. Tenant-aware agents and LangGraph

All eight proposed logical agents must receive a trusted tenant
execution context:

1.  Supervisor / Router Agent.
2.  Query Planning Agent.
3.  Knowledge Retrieval Agent.
4.  Data Analysis Agent.
5.  Tool Execution Agent.
6.  Response Synthesis Agent.
7.  Safety Review Agent.
8.  Document Processing Agent.

Requirements:

-   The Supervisor may route work only within the caller's authorized
    tenant and approved platform capabilities.
-   Agent registry entries must define owner, tenant scope
    (tenant-specific or explicitly platform-scoped), allowed tools, data
    access, model policy, status, and risk level.
-   Agent identities and delegated credentials must be distinct and
    scoped.
-   A tenant-specific agent cannot read another tenant's documents,
    memories, credentials, or checkpoints.
-   Document ingestion jobs must retain the originating tenant context
    through queueing, retries, and processing.
-   LangGraph thread IDs/checkpoint namespaces must be tenant-scoped and
    protected by authorization on read, update, resume, and delete.
-   Never rely on an opaque thread ID as an authorization mechanism.
-   Tool adapters must independently validate tenant scope and
    re-authorize sensitive actions.
-   Platform-level agents require explicit reviewed scope and audited
    cross-tenant behavior; do not create unrestricted agents by default.

## MT-8. Tenant-aware async execution and background jobs

-   Use `asyncio` for concurrent I/O within a request where operations
    are independent.
-   Use LangGraph for agent orchestration, state transitions, routing,
    checkpoints, and approval pauses.
-   Use a durable background job system for long-running document
    ingestion and other work that must survive process restarts.
-   Carry a signed or server-validated job context containing tenant ID,
    initiating subject, permissions/scope reference, correlation ID, and
    job ID.
-   Revalidate current tenant status and relevant authorization when a
    job starts and before sensitive side effects; do not treat an old
    queued message as permanent authorization.
-   Use tenant-aware concurrency limits, queue quotas, retries,
    cancellation, and dead-letter handling.
-   Ensure cancellation and retry cannot cause a job to switch tenant
    scope.
-   Bound parallel fan-out to protect model, database, storage, and
    external API capacity.
-   Do not use `asyncio.gather()` as a substitute for durable job
    orchestration or governance checks.

## MT-9. Tenant-aware Redis, memory, and LLM Gateway

-   Prefix cache keys and distributed coordination keys with tenant
    scope and relevant authorization/version dimensions.
-   Prevent cache collisions and cache poisoning across tenants.
-   Scope conversation and agent memory by tenant and authorized
    subject.
-   Enforce memory read/write authorization, retention, deletion, and
    provenance.
-   Scope LangGraph checkpoints and run state by tenant.
-   Enforce tenant-level model/provider allowlists, rate limits, token
    budgets, concurrency limits, and cost attribution.
-   Apply global platform limits in addition to tenant quotas.
-   Never allow tenant configuration to weaken mandatory platform safety
    or security policies.
-   Do not place credentials or unrestricted confidential content in
    Redis or memory.

## MT-10. Tenant audit, privacy, and operations

-   Every security-relevant audit event must identify the tenant when
    the action is tenant-scoped.
-   Prevent tenants from querying another tenant's audit records,
    metrics, reports, or incident details.
-   Keep platform operations and cross-tenant support access separately
    authorized and audited.
-   Define tenant-specific retention and deletion policies within
    platform-wide minimum requirements.
-   Tenant deletion must cover source files, chunks, embeddings,
    conversations, memory, checkpoints, reports, caches, queued jobs,
    and applicable derived artifacts, subject to documented legal holds
    and backup retention.
-   Ensure logs and traces do not leak one tenant's document content,
    secrets, or personal data to another tenant.
-   Add tenant-level usage, latency, error, model cost, storage, and
    quota metrics with safe aggregation.
-   Avoid exposing sensitive tenant identifiers in public telemetry or
    error messages.

## MT-11. Future isolation tiers

Design interfaces so the platform can support these deployment tiers
later:

  -----------------------------------------------------------------------
  Tier                    Isolation model         Intended use
  ----------------------- ----------------------- -----------------------
  Shared                  Shared application and  Standard customers
                          database with strict    
                          logical isolation       

  Dedicated data          Dedicated database      Customers requiring
                          and/or storage          stronger data isolation
                          resources per tenant    

  Dedicated deployment    Separate application    High-isolation
                          infrastructure and data enterprise environments
                          plane per tenant        
  -----------------------------------------------------------------------

Do not implement all tiers in the first release. Start with the shared
model, document the trade-offs, and introduce dedicated tiers only when
requirements justify the operational cost.

## MT-12. Mandatory multi-tenant acceptance tests

No phase that introduces tenant-owned data or execution is complete
without relevant tenant isolation tests. The full test suite must
include:

-   User from Tenant A cannot access Tenant B, even when guessing IDs,
    paths, thread IDs, or API parameters.
-   Multi-tenant user must explicitly select an authorized active
    tenant.
-   Suspended tenant and revoked membership are denied.
-   Browser-supplied tenant ID cannot override trusted server context.
-   OPA denies missing, invalid, or mismatched tenant context.
-   Database RLS denies cross-tenant SELECT, INSERT, UPDATE, and DELETE.
-   Attempts to change a record's tenant ID are rejected.
-   Vector, keyword, hybrid retrieval, reranking, and citations cannot
    leak cross-tenant data.
-   Supabase Storage upload, download, delete, and signed-URL flows
    enforce tenant boundaries.
-   Redis cache and distributed locks cannot collide across tenants.
-   Memory and LangGraph checkpoints cannot be read or resumed across
    tenants.
-   Agent routing and tool execution cannot escape the initiating tenant
    scope.
-   Queued jobs preserve tenant scope across retries, restarts, and
    cancellation.
-   LLM Gateway quotas and cost attribution are tenant-aware.
-   Audit, reports, metrics, and incident views are tenant-authorized.
-   Tenant offboarding and deletion handle source and derived data
    according to retention policy.
-   Platform support access requires explicit privilege and produces
    immutable audit evidence.

Add adversarial and integration tests, not only unit tests. A phase must
not be declared complete when a relevant tenant isolation test is
skipped or weakened.

## MT-13. Phase roadmap integration

-   **Phase 1:** Document tenancy model, trust boundaries,
    identity/membership source of truth, data-flow, threat model, and
    tenant isolation acceptance criteria.
-   **Phase 2:** Include local Supabase and supporting-service topology;
    document tenant-aware configuration and secrets.
-   **Phase 3:** Create tenant, user mapping, and membership schema
    foundations; add request context interfaces.
-   **Phase 4:** Implement tenant-aware identity context and agent
    registry.
-   **Phase 5:** Add OPA policies and tests for tenant scope.
-   **Phase 6:** Implement tenant-aware RBAC/ABAC, RLS, repository
    enforcement, and isolation tests.
-   **Phase 7:** Scope secrets and credentials to approved tenant/agent
    capabilities.
-   **Phase 8:** Implement tenant-scoped ingestion, Storage, metadata,
    chunks, embeddings, and retrieval filters.
-   **Phase 9--10:** Apply tenant scope to model evaluation, agent runs,
    state, and checkpoints.
-   **Phase 11:** Enforce tenant model allowlists, quotas, and cost
    attribution in the LLM Gateway.
-   **Phase 12:** Implement tenant-isolated memory.
-   **Phase 13--14:** Enforce tenant scope in MCP/A2A, tools, safety,
    and approval workflows.
-   **Phase 15--17:** Validate audit isolation, privacy, incident
    handling, adversarial isolation, performance, and E2E behavior.
-   **Phase 18:** Revalidate all tenant isolation controls after Azure
    migration and for each supported deployment tier.

------------------------------------------------------------------------

## Updated first Claude Code instruction --- Phase 1 with multi-tenancy

``` text
Read CLAUDE.md completely, including the mandatory Multi-Tenant Architecture section.

We are starting Phase 1 only: Requirements, Architecture, Threat Model, Governance Mapping, and Multi-Tenant Design for Auronexa GovernAI.

Inspect the repository and identify what already exists. Do not overwrite or delete existing files.

Prepare a detailed Phase 1 plan and, only after my approval, create the planning and architecture documents. Include:

1. System context and component architecture.
2. Shared multi-tenant application architecture and future dedicated isolation tiers.
3. Identity, tenant membership, active tenant selection, and trusted request-context design.
4. Request lifecycle and trust-boundary data-flow.
5. Threat model covering cross-tenant access, identity, agents, RAG, pgvector, Supabase Storage, LLM Gateway, tools, MCP/A2A, memory, Redis, and background jobs.
6. Mapping all 20 governance capabilities to services and enforcement points.
7. Tenant-aware database schema, RLS strategy, and backend database connection implications.
8. Tenant-filtered vector retrieval and private Storage access design.
9. Tenant-aware agent registry, LangGraph state/checkpoints, and async job execution.
10. Tenant model policies, rate/concurrency/token/cost budgets, audit, retention, and deletion.
11. Supabase local topology using Supabase CLI for PostgreSQL, pgvector, and Storage.
12. Keycloak as the human identity provider; do not use Supabase Auth as a second identity provider.
13. Supporting local services: OPA, Vault, Redis, and observability.
14. Azure target mapping and migration risks.
15. Functional/non-functional requirements, adversarial tenant-isolation tests, and acceptance criteria.
16. Risks, assumptions, architecture decisions, and open questions.

Do not provision Azure resources. Do not start Phase 2. First present the plan and wait for my approval.
```
