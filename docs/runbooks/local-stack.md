# Runbook — local stack

How to start, check and stop the Auronexa GovernAI local infrastructure. Design: ADR-040.

## Prerequisites

- Docker Desktop running (WSL 2 backend). Give it at least 6 GB of memory; close other heavy apps.
- Node.js 20+ (`node -v`), then `npm install` once at the repository root (installs the pinned
  Supabase CLI).
- `.env` at the repository root with `KEYCLOAK_ADMIN_PASSWORD`, `VAULT_DEV_ROOT_TOKEN`,
  `REDIS_PASSWORD` and `GRAFANA_ADMIN_PASSWORD` (long random strings; see `.env.example`).
- About 5 GB free disk space for images on the first run.

## Start

```powershell
npm run db:start              # Supabase: database, Storage, Studio (first run downloads images)
npm run db:status             # URLs and local keys — use these values, never guess them
docker compose up -d          # Keycloak, OPA, Vault, Redis
powershell -File scripts/check-local-stack.ps1
```

Optional:

```powershell
docker compose --profile monitoring up -d     # Prometheus, Grafana, Jaeger
docker compose --profile app up -d --build    # existing API, MCP servers and UI
```

## Services

| Service | URL (127.0.0.1 only) | Notes |
|---|---|---|
| Supabase database | `postgresql://…@127.0.0.1:54322/postgres` | Credentials from `npm run db:status` |
| Supabase API gateway + Storage | http://127.0.0.1:54321 | Backend only; service-role key never in the browser |
| Supabase Studio | http://127.0.0.1:54323 | Database admin UI |
| Keycloak | http://127.0.0.1:8180 | Admin user `KEYCLOAK_ADMIN_USER`; realm added in Phase 4 |
| OPA | http://127.0.0.1:8181 | Default deny; policy uploads over HTTP refused |
| Vault | http://127.0.0.1:8200 | Dev mode, in-memory: contents vanish on restart |
| Redis | `redis://:<REDIS_PASSWORD>@127.0.0.1:6390/0` | Password required |
| Prometheus / Grafana / Jaeger | :9020 / :3021 / :16686 | `monitoring` profile |
| API / UI | :8020 / :3020 | `app` profile |

## Stop

```powershell
docker compose --profile app --profile monitoring down   # keeps volumes (Keycloak data)
npm run db:stop                                          # keeps the Supabase database volume
```

`npx supabase db reset` and `docker compose down -v` **delete local data**. Use them only on this
machine, only when you mean to.

## Secrets (Vault, ADR-045)

Vault runs in dev mode (in-memory): **after every Vault restart** run

```powershell
cd backend; uv run python -m scripts.vault_bootstrap
```

It loads the provider keys and service tokens from `.env` into Vault, configures short-lived
database logins and the API's AppRole, then verifies least privilege as the API would (11
checks). With `SECRETS_BACKEND=vault` the API will not start while Vault is unreachable, and its
database connections use a Vault-issued login (`v-approle-auronexa-…`) that Vault drops when the
API shuts down (or after the 1 h lease if the process is killed).

## Sign-in (Keycloak, ADR-042)

```powershell
cd backend
uv run python -m scripts.keycloak_bootstrap     # realm, clients, demo users, memberships (idempotent)
uv run python -m scripts.dev_server             # API :8020
cd ..\frontend; npm run build; npm start        # UI :3020 → "Sign in with Keycloak"
```

Demo users (password: `KEYCLOAK_DEMO_USER_PASSWORD` in `.env`): `risk@`, `pm@`, `compliance@`,
`analyst@`, `fraud@`, `viewer@`, `admin@northwind.example.com`, `pm@contoso.example.com`, and
`consultant@shared.example.com` (member of both tenants: picks a workspace after sign-in).

Terminal access as a demo user: `uv run python -m scripts.api_call risk GET /api/v1/me`.
Agent kill switch: `uv run python -m scripts.agent_status set market suspended --reason "..."`.

`npm run test:e2e` runs `next dev` in the same `.next` folder: run `npm run build` again before
`npm start` afterwards.

## Database schema and data (ADR-041)

```powershell
npm run db:migrate                     # apply new supabase/migrations to the local stack
npm run db:migrations                  # list applied / pending migrations
cd backend; uv run python -m scripts.seed --url postgresql+psycopg://postgres:postgres@127.0.0.1:54322/postgres
npx supabase migration new <name>      # new schema change: write SQL, update src/db/models too
```

The API connects as the least-privilege role `auronexa_app` (ADR-044); migrations, seeding and
operator scripts use `DATABASE_ADMIN_URL`. After applying migrations on a fresh server, enable the
role's login once (roles are server-wide):

```powershell
cd backend; uv run python -m scripts.db_roles    # LOGIN + password from DB_APP_PASSWORD
```

Integration tests use a separate database (`auronexa_test`), never the main one:

```powershell
powershell -File scripts/reset-test-db.ps1          # drop/create, migrate, seed; prints the URL
$env:TEST_DATABASE_URL = 'postgresql+psycopg://postgres:postgres@127.0.0.1:54322/auronexa_test'
$env:TEST_APP_DATABASE_URL = 'postgresql+psycopg://auronexa_app:<DB_APP_PASSWORD>@127.0.0.1:54322/auronexa_test'
$env:OPA_TEST_URL = 'http://127.0.0.1:8181'         # policy parity (real OPA vs embedded mirror)
cd backend; uv run pytest tests/integration
```

## Documents and the knowledge base (ADR-046)

Uploads go `POST /api/v1/documents` → validated, scanned, stored privately in the Supabase
Storage bucket `documents` → `202 queued`. The ingestion worker inside the API parses, checks
PII, embeds locally and indexes; poll `GET /api/v1/documents/{id}` until `ready` (or `rejected` /
`failed`, with the reason). `GET …/{id}/download` returns a 60-second signed URL; `DELETE` removes
rows and stored objects.

```powershell
cd backend; uv run python -m scripts.ingest_kb   # load the demo knowledge base through the same pipeline
```

The first run downloads the embedding model (`BAAI/bge-small-en-v1.5`, ~130 MB) into the
Hugging Face cache. Jobs that keep failing stop after 3 attempts; the error is on the document.

## Models, evaluation and supply chain (ADR-047)

Only models approved in the registry are called. Every process refreshes the registry within
about 15 seconds.

```powershell
cd backend
uv run python -m scripts.model_registry list
uv run python -m scripts.model_registry suspend <provider:model> --reason "INC-…"   # kill switch
uv run python -m scripts.evaluate --suite rag                       # recorded, with provenance
uv run python -m scripts.evaluate --suite rag --answers --candidate anthropic:claude-haiku-5-5
uv run python -m scripts.model_registry approve <provider:model> --evidence <run id> --reason "…"
uv run python -m scripts.prompts            # prompt lock check; --bump after editing a prompt
uv run python -m scripts.supply_chain       # SBOMs, vulnerability scans, manifest → provenance/
```

Bringing a suspended model back needs `approve` with a passed evaluation run that covered it.
After changing `infrastructure/opa/policies/auronexa/data.json`, run `docker compose restart opa`.

## Agent runs (ADR-048)

```powershell
cd backend
uv run python -m scripts.agent_status set supervisor suspended --reason "INC-…"   # stop all runs
uv run python -m scripts.agent_status set supervisor active --reason "resolved"
uv run python -m scripts.api_call pm GET /api/v1/runs/<requestId>          # status and budget use
uv run python -m scripts.api_call pm POST /api/v1/runs/<requestId>/cancel  # owner or admin
```

Checkpoints are encrypted with `CHECKPOINT_ENCRYPTION_KEY` (Vault `platform/services`). Without
it, runs cannot pause for approval. After adding or rotating the key, run
`scripts.vault_bootstrap`. Rotating the key makes paused runs unreadable, so decide pending
approvals first.

## Incidents, risks and audit integrity (ADR-053)

```powershell
cd backend
uv run python -m scripts.incident open --severity sev2 --title "…" --summary "…"
uv run python -m scripts.incident contain <id> --suspend-model <provider:model> --stop-runs --note "…"
uv run python -m scripts.incident restore <id> --resume-runs --note "…"
uv run python -m scripts.incident resolve <id> --note "…"
uv run python -m scripts.incident close <id> --review "root cause, impact, follow-ups"
uv run python -m scripts.api_call compliance GET /api/v1/governance/audit-integrity
uv run python -m scripts.api_call compliance GET /api/v1/governance/risks
```

The backend's readiness (`GET /health/ready`) requires OPA and Vault (and Keycloak once
`KEYCLOAK_ISSUER_URL` is set): if one is down it answers 503 — fail closed.

## Policy tests

```powershell
# Same roots as the server (so data.json loads as data.auronexa). /opa is the binary in the image.
docker run --rm -v "${PWD}/infrastructure/opa/policies:/policies:ro" -v "${PWD}/infrastructure/opa/system:/system:ro" openpolicyagent/opa:1.23.0-static test /policies /system -v
docker compose restart opa             # after editing policies or data.json (loaded at start)
```

## Troubleshooting

| Symptom | Fix |
|---|---|
| `docker` cannot connect to `dockerDesktopLinuxEngine` | Start Docker Desktop and wait until it reports running |
| Compose: `set KEYCLOAK_ADMIN_PASSWORD in .env` | Add the four local secrets to `.env` |
| Containers killed / Docker Desktop freezes | Low memory: stop the `monitoring`/`app` profiles, close apps, or restart Docker Desktop (`wsl --shutdown`) |
| A port is already in use | `netstat -ano \| findstr :<port>` and stop the old process or container |
| Keycloak `unhealthy` for the first minute | Normal on first start (build step); `start_period` is 90 s |
| Backend can't reach Redis from the host | Put the password in `REDIS_URL` (`redis://:<password>@127.0.0.1:6390/0`) |

## Safety notes

- Keycloak `start-dev` and Vault `-dev` are not production modes. Never expose these ports beyond
  this machine.
- Never put the Supabase service-role key, database password, Vault token or any API key into
  frontend (`NEXT_PUBLIC_*` / `VITE_*`) variables.
