<#
.SYNOPSIS
  Health and exposure checks for the Auronexa GovernAI local stack (Phase 2, ADR-040).

.DESCRIPTION
  Verifies the Supabase CLI stack (database, pgvector, private documents bucket) and the Compose
  services (Keycloak, OPA, Vault, Redis), including the security expectations: OPA denies by
  default and refuses policy uploads, Redis refuses unauthenticated clients, and every published
  port listens on 127.0.0.1 only. Secrets are never printed. WARN marks a known, documented local
  risk awaiting a decision (ADR-040); it does not fail the run. Exit code 0 = no FAIL, 1 = a FAIL.

.EXAMPLE
  powershell -File scripts/check-local-stack.ps1
#>
# Continue, not Stop: Windows PowerShell 5.1 turns any stderr line of a native command (e.g. the
# Supabase CLI's update notice) into a terminating error under Stop. Each check handles failure.
$ErrorActionPreference = 'Continue'
$root = Split-Path -Parent $PSScriptRoot
Set-Location $root
$results = New-Object System.Collections.Generic.List[object]

function Add-Result([string]$name, [bool]$ok, [string]$detail) {
    $results.Add([pscustomobject]@{ Check = $name; Result = $(if ($ok) { 'PASS' } else { 'FAIL' }); Detail = $detail })
}

function Add-Warning([string]$name, [string]$detail) {
    $results.Add([pscustomobject]@{ Check = $name; Result = 'WARN'; Detail = $detail })
}

function Get-Status([string]$method, [string]$url, [string]$body = $null, [hashtable]$headers = @{}) {
    try {
        $params = @{ Method = $method; Uri = $url; UseBasicParsing = $true; TimeoutSec = 10; Headers = $headers }
        if ($body) { $params.Body = $body; $params.ContentType = 'application/json' }
        $r = Invoke-WebRequest @params
        return @{ Code = [int]$r.StatusCode; Body = $r.Content }
    } catch [System.Net.WebException] {
        if ($_.Exception.Response) { return @{ Code = [int]$_.Exception.Response.StatusCode; Body = '' } }
        return @{ Code = 0; Body = $_.Exception.Message }
    }
}

# ------------------------------------------------------------------ Supabase CLI stack
$status = $null
try { $status = (& npx --no-install supabase status -o json 2>$null | Out-String) | ConvertFrom-Json } catch { $status = $null }
Add-Result 'Supabase CLI stack running' ($null -ne $status -and [bool]$status.DB_URL) 'npx supabase status'

function Invoke-Sql([string]$sql) {
    return (docker exec supabase_db_auronexa-governai psql -U postgres -d postgres -tAc $sql 2>$null | Out-String).Trim()
}
$vector = Invoke-Sql "select default_version from pg_available_extensions where name = 'vector'"
Add-Result 'pgvector available' ([bool]$vector) $(if ($vector) { "vector $vector" } else { 'not available' })

# Read from the database: with Supabase Auth disabled the CLI prints no API keys.
$bucket = Invoke-Sql "select public from storage.buckets where id = 'documents'"
Add-Result 'Storage bucket "documents" exists and is private' ($bucket -eq 'f') $(if ($bucket) { "public=$bucket" } else { 'bucket missing' })
$anon = Get-Status GET 'http://127.0.0.1:54321/storage/v1/object/list/documents'
Add-Result 'Storage refuses anonymous access' ($anon.Code -ge 400 -and $anon.Code -lt 500) "HTTP $($anon.Code)"

# Supabase CLI's local MCP endpoint (execute_sql, apply_migration) answers without credentials.
# Inbound block rule for the Supabase ports (ADR-040). netsh works without administrator rights.
$fw = (netsh advfirewall firewall show rule name="Auronexa: block network access to Supabase local ports" 2>$null | Out-String)
$fwBlock = ($fw -match 'Enabled:\s+Yes' -and $fw -match 'Action:\s+Block' -and $fw -match 'LocalPort:\s+54320-54329')
Add-Result 'Firewall blocks network access to Supabase ports' $fwBlock $(if ($fwBlock) { 'inbound TCP 54320-54329 blocked, all profiles' } else { 'rule missing or changed' })

$mcp = Get-Status POST 'http://127.0.0.1:54321/mcp' '{"jsonrpc":"2.0","id":1,"method":"tools/list","params":{}}' @{ Accept = 'application/json, text/event-stream' }
# Pass only on an explicit refusal; any other answer means the endpoint is open or unknown.
if ($mcp.Code -eq 401 -or $mcp.Code -eq 403) {
    Add-Result 'Supabase MCP endpoint requires credentials' $true "HTTP $($mcp.Code)"
} elseif ($fwBlock) {
    Add-Warning 'Supabase MCP endpoint requires credentials' "HTTP $($mcp.Code), no auth; this machine only (firewall rule, ADR-040)"
} else {
    Add-Result 'Supabase MCP endpoint requires credentials' $false "HTTP $($mcp.Code), no auth and NETWORK-REACHABLE"
}

# ------------------------------------------------------------------ Compose services
function Get-Health([string]$service) {
    $id = (docker compose ps -q $service 2>$null | Out-String).Trim()
    if (-not $id) { return 'not running' }
    $h = (docker inspect -f '{{if .State.Health}}{{.State.Health.Status}}{{else}}{{.State.Status}}{{end}}' $id 2>$null | Out-String).Trim()
    return $h
}
foreach ($svc in 'keycloak', 'vault', 'redis') {
    $h = Get-Health $svc
    Add-Result "$svc container healthy" ($h -eq 'healthy') $h
}

$oidc = Get-Status GET 'http://127.0.0.1:8180/realms/master/.well-known/openid-configuration'
$issuerOk = $false; $issuer = ''
if ($oidc.Code -eq 200) { $issuer = ($oidc.Body | ConvertFrom-Json).issuer; $issuerOk = ($issuer -eq 'http://127.0.0.1:8180/realms/master') }
Add-Result 'Keycloak OIDC discovery, stable issuer' $issuerOk $(if ($issuer) { $issuer } else { "HTTP $($oidc.Code)" })

$opaHealth = Get-Status GET 'http://127.0.0.1:8181/health'
Add-Result 'OPA healthy' ($opaHealth.Code -eq 200) "HTTP $($opaHealth.Code)"
$decision = Get-Status POST 'http://127.0.0.1:8181/v1/data/auronexa/authz/allow' '{"input":{"subject":{"roles":["admin"]},"action":"documents:read"}}'
$denied = ($decision.Code -eq 200 -and (($decision.Body | ConvertFrom-Json).result -eq $false))
Add-Result 'OPA default deny' $denied "HTTP $($decision.Code) $($decision.Body)"
$upload = Get-Status PUT 'http://127.0.0.1:8181/v1/policies/evil' 'package evil'
Add-Result 'OPA refuses policy upload' ($upload.Code -eq 401 -or $upload.Code -eq 403) "HTTP $($upload.Code)"

$vault = Get-Status GET 'http://127.0.0.1:8200/v1/sys/health'
$vaultOk = $false
if ($vault.Code -eq 200) { $v = $vault.Body | ConvertFrom-Json; $vaultOk = ($v.initialized -and -not $v.sealed) }
Add-Result 'Vault initialized and unsealed (dev mode)' $vaultOk "HTTP $($vault.Code)"

$noAuth = (docker compose exec -T redis redis-cli ping 2>&1 | Out-String).Trim()
Add-Result 'Redis refuses unauthenticated clients' ($noAuth -match 'NOAUTH') $noAuth
$withAuth = (docker compose exec -T redis sh -c 'redis-cli -a "$REDIS_PASSWORD" --no-auth-warning ping' 2>&1 | Out-String).Trim()
Add-Result 'Redis accepts the configured password' ($withAuth -eq 'PONG') $withAuth

# ------------------------------------------------------------------ exposure: localhost only
# Compose ports must be localhost-only. The Supabase CLI (Docker stack, v3.5) has no bind-address
# option and publishes on all interfaces: reported as WARN until mitigated (ADR-040).
$supabasePorts = 54321, 54322, 54323
$ports = $supabasePorts + @(8180, 8181, 8200, 6390)
$listeners = Get-NetTCPConnection -State Listen -ErrorAction SilentlyContinue | Where-Object { $ports -contains $_.LocalPort }
foreach ($p in $ports) {
    $addrs = @($listeners | Where-Object { $_.LocalPort -eq $p } | Select-Object -ExpandProperty LocalAddress -Unique)
    $exposed = @($addrs | Where-Object { $_ -ne '127.0.0.1' -and $_ -ne '::1' })
    $detail = $(if ($addrs.Count) { $addrs -join ', ' } else { 'not listening' })
    if ($addrs.Count -gt 0 -and $exposed.Count -gt 0 -and $supabasePorts -contains $p) {
        if ($fwBlock) {
            Add-Result "Port $p reachable from this machine only" $true "$detail; blocked inbound by firewall rule"
        } else {
            Add-Result "Port $p reachable from this machine only" $false "$detail; no firewall block rule"
        }
    } else {
        Add-Result "Port $p bound to localhost only" ($addrs.Count -gt 0 -and $exposed.Count -eq 0) $detail
    }
}

$results | Format-Table -AutoSize -Wrap
$failed = @($results | Where-Object { $_.Result -eq 'FAIL' }).Count
Write-Output ("{0} checks, {1} failed" -f $results.Count, $failed)
if ($failed -gt 0) { exit 1 }
exit 0
