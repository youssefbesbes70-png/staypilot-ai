
[CmdletBinding()]
param(
    [ValidateRange(1024, 65535)]
    [int]$Port = 8000,
    [switch]$Fallback,
    [switch]$InStayDemo,
    [switch]$InstallDependencies
)

$ErrorActionPreference = 'Stop'
$projectRoot = Split-Path -Parent $PSScriptRoot
$python = Join-Path $projectRoot '.venv\Scripts\python.exe'
$previousDbPath = $env:STAYPILOT_DB_PATH
$previousDatabaseUrl = $env:DATABASE_URL
$previousDemoPassword = $env:STAYPILOT_DEMO_PASSWORD
$previousLlmEnabled = $env:LLM_ENABLED
$previousDemoClock = $env:STAYPILOT_DEMO_CLOCK
$previousAnalyticsDemo = $env:STAYPILOT_SYNTHETIC_ANALYTICS

function Invoke-DemoPython {
    & $python @args
    if ($LASTEXITCODE -ne 0) {
        throw "Python step failed with exit code $LASTEXITCODE. See the output above."
    }
}

Push-Location -LiteralPath $projectRoot
try {
    if (-not (Test-Path -LiteralPath $python -PathType Leaf)) {
        if (-not $InstallDependencies) {
            throw 'The project virtual environment is absent. Run .\scripts\start-demo.ps1 -InstallDependencies once.'
        }
        python -m venv .venv
        if ($LASTEXITCODE -ne 0) { throw 'Could not create the virtual environment. Check that Python is installed.' }
    }
    if ($InstallDependencies) {
        Invoke-DemoPython -m pip install -r requirements.txt
    }
    & $python -c 'import fastapi, uvicorn, sqlalchemy, pydantic, pytest, httpx2; from google import genai; from websockets.asyncio.client import connect'
    if ($LASTEXITCODE -ne 0) {
        throw 'A required package is missing. Run .\scripts\start-demo.ps1 -InstallDependencies.'
    }
    Invoke-DemoPython -m pip check
    $env:DATABASE_URL = $null
    $env:STAYPILOT_DEMO_PASSWORD = $null
    $env:STAYPILOT_DB_PATH = Join-Path $projectRoot ('data/judges-' + [guid]::NewGuid().ToString('N') + '.db')
    Invoke-DemoPython -m backend.seed
    $env:STAYPILOT_SYNTHETIC_ANALYTICS = 'false'
    if ($InStayDemo) {
        $env:STAYPILOT_DEMO_CLOCK = '2026-12-12T12:00:00+00:00'
        $env:STAYPILOT_SYNTHETIC_ANALYTICS = 'true'
        Write-Host 'Guest demo uses simulated in-stay time. Scenario Lab uses a separate fictional replay clock.'
    }

    if ($Fallback) {
        $env:LLM_ENABLED = 'false'
        Write-Host 'Mode: deterministic fallback (requested).'
    } else {
        & $python -m backend.check_llm
        if ($LASTEXITCODE -eq 0) {
            Write-Host 'Mode: Gemini connectivity verified. Individual turns can still fall back.'
        } else {
            $env:LLM_ENABLED = 'false'
            Write-Host 'Mode: deterministic fallback for this run. Guest support and Scenario Lab remain available.'
        }
    }

    Write-Host "Judge demo: http://127.0.0.1:$Port/demo"
    Write-Host "Isolated database: $env:STAYPILOT_DB_PATH"
    Write-Host 'Press Ctrl+C to stop. Run this script again for fresh demo state.'
    Invoke-DemoPython -m uvicorn backend.main:app --host 127.0.0.1 --port $Port
} finally {
    $env:STAYPILOT_DB_PATH = $previousDbPath
    $env:DATABASE_URL = $previousDatabaseUrl
    $env:STAYPILOT_DEMO_PASSWORD = $previousDemoPassword
    $env:LLM_ENABLED = $previousLlmEnabled
    $env:STAYPILOT_DEMO_CLOCK = $previousDemoClock
    $env:STAYPILOT_SYNTHETIC_ANALYTICS = $previousAnalyticsDemo
    Pop-Location
}
