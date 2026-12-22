<#
.SYNOPSIS
  (Re)create the integration-test database on the local Supabase server (ADR-041).

.DESCRIPTION
  Drops and recreates `auronexa_test` (never the main `postgres` database), applies
  supabase/migrations with the portable runner, loads the synthetic seed, and prints the
  TEST_DATABASE_URL to use. Local development only: it uses the Supabase CLI's well-known local
  credentials and refuses to run against anything but the local Supabase container.

.EXAMPLE
  powershell -File scripts/reset-test-db.ps1
  $env:TEST_DATABASE_URL = '<printed url>'; cd backend; uv run pytest tests/integration
#>
$ErrorActionPreference = 'Continue'
$root = Split-Path -Parent $PSScriptRoot
$container = 'supabase_db_auronexa-governai'
$database = 'auronexa_test'

$running = (docker inspect -f '{{.State.Running}}' $container 2>$null | Out-String).Trim()
if ($running -ne 'true') { Write-Error "Local Supabase is not running: npm run db:start"; exit 1 }

docker exec $container psql -U postgres -d postgres -qc "DROP DATABASE IF EXISTS $database WITH (FORCE)" | Out-Null
docker exec $container psql -U postgres -d postgres -qc "CREATE DATABASE $database"
if ($LASTEXITCODE -ne 0) { Write-Error 'could not create the test database'; exit 1 }

$url = "postgresql+psycopg://postgres:postgres@127.0.0.1:54322/$database"
Push-Location (Join-Path $root 'backend')
try {
    $env:AURONEXA_TESTING = '1'
    uv run python -m scripts.apply_migrations --url $url
    if ($LASTEXITCODE -ne 0) { Write-Error 'migrations failed'; exit 1 }
    uv run python -m scripts.seed --url $url | Out-Null
    if ($LASTEXITCODE -ne 0) { Write-Error 'seed failed'; exit 1 }
} finally {
    Pop-Location
}
Write-Output "Test database ready. Use:"
Write-Output "  `$env:TEST_DATABASE_URL = '$url'"
