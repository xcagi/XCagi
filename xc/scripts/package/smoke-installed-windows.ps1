param(
  [string]$BaseUrl = 'http://127.0.0.1:17500',
  [string]$ProductSku = 'enterprise',
  [string]$InstalledExe = '',
  [switch]$RestartApp,
  [switch]$OfflinePairing,
  [int]$ReadyTimeoutSeconds = 180,
  [string[]]$RequiredModIds = @(
    'xcagi-erp-domain-bridge',
    'xcagi-approval-bridge',
    'xcagi-customer-service-bridge',
    'xcagi-model-payment-bridge',
    'xcagi-lan-license-bridge',
    'xcagi-neuro-bus-bridge',
    'xcagi-office-employee-pack-bridge',
    'xcagi-planner-bridge',
    'xcagi-workflow-visualization-bridge'
  )
)

$ErrorActionPreference = 'Stop'

function Get-DefaultInstalledExe {
  if (-not $env:LOCALAPPDATA) {
    throw 'LOCALAPPDATA is not set; pass -InstalledExe explicitly'
  }
  return (Join-Path $env:LOCALAPPDATA 'Programs\XCAGI\XCAGI.exe')
}

function Invoke-XcagiJson {
  param(
    [Parameter(Mandatory = $true)]
    [string]$Path,
    [ValidateSet('GET', 'POST')]
    [string]$Method = 'GET',
    [object]$Body = $null,
    [int]$TimeoutSec = 15
  )

  $uri = $BaseUrl.TrimEnd('/') + $Path
  if ($Method -eq 'POST') {
    $jsonBody = if ($null -eq $Body) { '{}' } else { $Body | ConvertTo-Json -Depth 16 }
    $resp = Invoke-WebRequest -Uri $uri -Method Post -Body $jsonBody -ContentType 'application/json' -UseBasicParsing -TimeoutSec $TimeoutSec
  } else {
    $resp = Invoke-WebRequest -Uri $uri -UseBasicParsing -TimeoutSec $TimeoutSec
  }
  if ($resp.StatusCode -lt 200 -or $resp.StatusCode -ge 300) {
    throw "$Path returned HTTP $($resp.StatusCode)"
  }
  return ($resp.Content | ConvertFrom-Json)
}

function Get-EnvelopeData {
  param([object]$Payload)
  if ($Payload -and ($Payload.PSObject.Properties.Name -contains 'data')) {
    return $Payload.data
  }
  return $Payload
}

function Invoke-XcagiExpectDenied {
  # Legacy business compat routes are gated by business_scope_gate: on the
  # enterprise runtime an anonymous request must be rejected (401 without a
  # session). A 2xx here means the scope gate silently regressed.
  param(
    [Parameter(Mandatory = $true)]
    [string]$Path,
    [int]$TimeoutSec = 15
  )
  $uri = $BaseUrl.TrimEnd('/') + $Path
  try {
    $resp = Invoke-WebRequest -Uri $uri -UseBasicParsing -TimeoutSec $TimeoutSec
  } catch {
    $status = 0
    if ($_.Exception.Response) { $status = [int]$_.Exception.Response.StatusCode }
    if ($status -eq 401 -or $status -eq 403) { return $status }
    throw "$Path expected 401/403 without a session, got HTTP $status"
  }
  throw "$Path returned HTTP $($resp.StatusCode); the legacy business scope gate did not reject an anonymous request"
}

function Wait-XcagiReady {
  $deadline = (Get-Date).AddSeconds($ReadyTimeoutSeconds)
  $healthOk = $false
  while ((Get-Date) -lt $deadline) {
    try {
      $resp = Invoke-WebRequest -Uri ($BaseUrl.TrimEnd('/') + '/api/health') -UseBasicParsing -TimeoutSec 2
      if ($resp.StatusCode -eq 200) { $healthOk = $true }
    } catch {
      Start-Sleep -Seconds 2
      continue
    }
    if (-not $healthOk) {
      Start-Sleep -Seconds 2
      continue
    }
    # 桌面冷启：health 先通，Mod/路由还在后台装载；必须等 readyForUi 再做业务冒烟
    try {
      $status = Invoke-XcagiJson '/api/desktop/status'
      if ($status.readyForUi -and $status.modsReady) {
        Write-Host "ready: readyForUi=$($status.readyForUi);modsReady=$($status.modsReady);storageMode=$($status.storageMode)"
        return
      }
      Write-Host "waiting: readyForUi=$($status.readyForUi);modsReady=$($status.modsReady)"
    } catch {
      Write-Host "waiting: desktop-status not ready yet ($($_.Exception.Message))"
    }
    Start-Sleep -Seconds 3
  }
  if (-not $healthOk) {
    throw "Backend did not become ready: $BaseUrl/api/health"
  }
  throw "Desktop did not become readyForUi/modsReady within ${ReadyTimeoutSeconds}s"
}

function Invoke-Check {
  param(
    [Parameter(Mandatory = $true)]
    [string]$Name,
    [Parameter(Mandatory = $true)]
    [scriptblock]$Body
  )
  try {
    $detail = & $Body
    $script:PassCount += 1
    Write-Host "PASS $Name $detail"
  } catch {
    $script:FailCount += 1
    Write-Host "FAIL $Name $($_.Exception.Message)"
  }
}

if ($RestartApp) {
  if (-not $InstalledExe) {
    $InstalledExe = Get-DefaultInstalledExe
  }
  if (-not (Test-Path $InstalledExe)) {
    throw "Installed exe not found: $InstalledExe"
  }
  Get-Process XCAGI,xcagi-backend -ErrorAction SilentlyContinue |
    Stop-Process -Force -ErrorAction SilentlyContinue
  Start-Sleep -Seconds 2
  Start-Process -FilePath $InstalledExe | Out-Null
}

Wait-XcagiReady

$script:PassCount = 0
$script:FailCount = 0

Invoke-Check 'health' {
  $resp = Invoke-WebRequest -Uri ($BaseUrl.TrimEnd('/') + '/api/health') -UseBasicParsing -TimeoutSec 5
  "code=$($resp.StatusCode)"
}

Invoke-Check 'desktop-status' {
  $status = Invoke-XcagiJson '/api/desktop/status'
  if (-not $status.readyForUi) { throw 'readyForUi false' }
  if (-not $status.modsReady) { throw 'modsReady false' }
  "readyForUi=$($status.readyForUi);modsReady=$($status.modsReady);storageMode=$($status.storageMode)"
}

Invoke-Check 'runtime-product-sku' {
  $payload = Invoke-XcagiJson '/api/runtime/product-sku'
  $data = Get-EnvelopeData $payload
  if ($data.sku -ne $ProductSku) {
    throw "sku=$($data.sku), expected=$ProductSku"
  }
  "sku=$($data.sku);enterprise=$($data.is_enterprise_edition)"
}

Invoke-Check 'mods-list' {
  $payload = Invoke-XcagiJson '/api/mods'
  $mods = @(Get-EnvelopeData $payload)
  $ids = @($mods | ForEach-Object { $_.id })
  foreach ($modId in $RequiredModIds) {
    if (-not ($ids -contains $modId)) {
      throw "missing $modId"
    }
  }
  "count=$($ids.Count)"
}

Invoke-Check 'mods-loading-status' {
  $payload = Invoke-XcagiJson '/api/mods/loading-status'
  $data = Get-EnvelopeData $payload
  if ($data.load_mismatch) { throw 'load_mismatch true' }
  if ($data.partial_failure) { throw 'partial_failure true' }
  "loaded=$($data.mods_loaded);partial_failure=$($data.partial_failure)"
}

foreach ($modId in $RequiredModIds) {
  Invoke-Check "mod-detail:$modId" {
    $payload = Invoke-XcagiJson "/api/mods/$modId"
    $data = Get-EnvelopeData $payload
    if ($data.id -ne $modId) { throw "id=$($data.id)" }
    'code=200'
  }
}

Invoke-Check 'purchase-summary' {
  Invoke-XcagiJson '/api/purchase/summary' | Out-Null
  'code=200'
}

Invoke-Check 'report-dashboard' {
  Invoke-XcagiJson '/api/report/dashboard' | Out-Null
  'code=200'
}

if ($OfflinePairing) {
  Invoke-Check 'mobile-pairing-unavailable-offline' {
    $uri = [uri]($BaseUrl.TrimEnd('/') + '/api/mobile/v1/pairing/issue')
    if (-not $uri.IsLoopback) { throw 'Offline pairing check requires the installed loopback API' }
    Add-Type -AssemblyName System.Net.Http
    $client = [Net.Http.HttpClient]::new()
    $request = [Net.Http.StringContent]::new('{}', [Text.Encoding]::UTF8, 'application/json')
    try {
      $client.Timeout = [TimeSpan]::FromSeconds(10)
      $response = $client.PostAsync($uri, $request).GetAwaiter().GetResult()
      try {
        $status = [int]$response.StatusCode
        if ($status -ne 503) { throw "Offline pairing returned HTTP $status instead of 503" }
        $payload = $response.Content.ReadAsStringAsync().GetAwaiter().GetResult() | ConvertFrom-Json
        if ($payload.code -ne 503 -or $payload.success -isnot [bool] -or $payload.success -or
            $payload.PSObject.Properties.Name -notcontains 'data' -or $null -ne $payload.data) {
          throw 'Offline pairing must report unavailability without issuing a payload'
        }
        'code=503; issued=false'
      } finally { $response.Dispose() }
    } finally { $request.Dispose(); $client.Dispose() }
  }
} else {
  Invoke-Check 'mobile-pairing-issue' {
    $payload = Invoke-XcagiJson '/api/mobile/v1/pairing/issue' -Method POST -Body @{
      deviceName = 'PackageSmoke'
      platform = 'windows-smoke'
    } -TimeoutSec 10
    $data = Get-EnvelopeData $payload
    $code = @($data.shortCode, $data.code, $data.pairingCode) | Where-Object { $_ } | Select-Object -First 1
    if ($payload.code -ne 200 -or $payload.success -isnot [bool] -or -not $payload.success -or
        [string]$code -cnotmatch '^[0-9]{6}
  Invoke-XcagiJson '/api/mod/xcagi-erp-domain-bridge/products/list?page=1&per_page=1' | Out-Null
  'code=200'
}

Invoke-Check 'erp-mod-purchase-units' {
  Invoke-XcagiJson '/api/mod/xcagi-erp-domain-bridge/purchase_units' | Out-Null
  'code=200'
}

Invoke-Check 'compat-products-list-anonymous-denied' {
  $status = Invoke-XcagiExpectDenied '/api/products/list?page=1&per_page=1'
  "code=$status"
}

Invoke-Check 'compat-purchase-units-anonymous-denied' {
  $status = Invoke-XcagiExpectDenied '/api/purchase_units'
  "code=$status"
}

Write-Host "SMOKE_PASS=$script:PassCount"
Write-Host "SMOKE_FAIL=$script:FailCount"

if ($script:FailCount -ne 0) {
  throw "Installed Windows smoke failed: $script:FailCount"
}
) { throw 'Missing a valid issued pairing code' }
    'code=200; issued=true'
  }
}

Invoke-Check 'erp-mod-products-list' {
  Invoke-XcagiJson '/api/mod/xcagi-erp-domain-bridge/products/list?page=1&per_page=1' | Out-Null
  'code=200'
}

Invoke-Check 'erp-mod-purchase-units' {
  Invoke-XcagiJson '/api/mod/xcagi-erp-domain-bridge/purchase_units' | Out-Null
  'code=200'
}

Invoke-Check 'compat-products-list-anonymous-denied' {
  $status = Invoke-XcagiExpectDenied '/api/products/list?page=1&per_page=1'
  "code=$status"
}

Invoke-Check 'compat-purchase-units-anonymous-denied' {
  $status = Invoke-XcagiExpectDenied '/api/purchase_units'
  "code=$status"
}

Write-Host "SMOKE_PASS=$script:PassCount"
Write-Host "SMOKE_FAIL=$script:FailCount"

if ($script:FailCount -ne 0) {
  throw "Installed Windows smoke failed: $script:FailCount"
}
