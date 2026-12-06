# Dot-source in PowerShell:  . .\scripts\fhd-set-database-url.ps1
$FhdRoot = (Resolve-Path (Join-Path $PSScriptRoot '..')).Path
$env:FHD_REPO_ROOT = $FhdRoot
$xcagi = Join-Path $FhdRoot 'XCAGI'

function Test-TcpPort([int]$Port) {
    try {
        $c = New-Object Net.Sockets.TcpClient
        $c.Connect('127.0.0.1', $Port)
        $c.Dispose()
        return $true
    } catch {
        return $false
    }
}

$python = Join-Path $FhdRoot '.venv\Scripts\python.exe'
if (-not (Test-Path -LiteralPath $python)) { $python = Join-Path $xcagi '.venv\Scripts\python.exe' }
if (-not (Test-Path -LiteralPath $python)) { $python = 'python' }
Push-Location -LiteralPath $FhdRoot
try {
    $settings = & $python -c "import json, os; from app.utils.deployment import load_project_dotenv; load_project_dotenv(); print(json.dumps({k: os.environ[k] for k in ('DATABASE_URL', 'VECTOR_DB_URL') if k in os.environ}))"
    if ($LASTEXITCODE -ne 0) { throw 'Could not read project database settings.' }
    $settings = ConvertFrom-Json -InputObject $settings
    foreach ($key in $settings.PSObject.Properties) {
        [Environment]::SetEnvironmentVariable($key.Name, $key.Value, 'Process')
    }
} finally {
    Pop-Location
}

$p5433 = Test-TcpPort 5433
$p5432 = Test-TcpPort 5432

if (-not $env:DATABASE_URL) {
    if ($p5433) { $port = 5433 }
    elseif ($p5432) { $port = 5432 }
    else { $port = 5433 }
    $env:DATABASE_URL = "postgresql+psycopg://xcagi:xcagi@127.0.0.1:$port/xcagi"
}

$xcagiApp = Join-Path $xcagi 'app'
if (Test-Path -LiteralPath $xcagiApp) {
    $prefix = "$xcagi;$FhdRoot"
    if (-not $env:PYTHONPATH) {
        $env:PYTHONPATH = $prefix
    } elseif ($env:PYTHONPATH -notlike "*$xcagi*") {
        $env:PYTHONPATH = "$prefix;$($env:PYTHONPATH)"
    }
} elseif (-not $env:PYTHONPATH) {
    $env:PYTHONPATH = $FhdRoot
}
