# Installs this build on first use, then runs it on this computer only.
$ErrorActionPreference = 'Stop'
Set-Location -LiteralPath $PSScriptRoot
$build = Get-Content -Raw -LiteralPath 'stage.json' | ConvertFrom-Json

function Stop-WithMessage([string]$Text) {
    Write-Host $Text
    exit 1
}

function Test-PortFree([int]$Port) {
    $listener = New-Object System.Net.Sockets.TcpListener ([System.Net.IPAddress]::Loopback), $Port
    $listener.ExclusiveAddressUse = $true
    try { $listener.Start(); return $true } catch { return $false } finally { $listener.Stop() }
}

function Find-Python {
    foreach ($candidate in @(@('python'), @('py', '-3'))) {
        if (-not (Get-Command $candidate[0] -ErrorAction SilentlyContinue)) { continue }
        $options = @($candidate | Select-Object -Skip 1)
        $path = & $candidate[0] @options -c "import sys; print(sys.executable if sys.version_info >= (3, 11) else '')"
        if ($LASTEXITCODE -eq 0 -and $path) { return $path }
    }
}

if (-not (Test-PortFree $build.port)) {
    Stop-WithMessage "Port $($build.port) is already in use. Close the other copy of AI Workbench ($($build.stage)) and try again."
}

$python = Join-Path $PSScriptRoot '.venv\Scripts\python.exe'
$installed = Join-Path $PSScriptRoot '.venv\installed.txt'
if (-not (Test-Path -LiteralPath $installed)) {
    $systemPython = Find-Python
    if (-not $systemPython) {
        Stop-WithMessage 'Python 3.11 or newer was not found. Install it from https://www.python.org/downloads/ and try again.'
    }
    Write-Host 'Installing AI Workbench. This happens once and takes a few minutes.'
    & $systemPython -m venv .venv
    if ($LASTEXITCODE -ne 0) { Stop-WithMessage 'Could not create the Python environment.' }
    $wheel = (Get-ChildItem -LiteralPath $PSScriptRoot -Filter '*.whl' | Select-Object -First 1).FullName
    & $python -m pip install --quiet --disable-pip-version-check --constraint constraints.txt "$wheel[providers,agent]"
    if ($LASTEXITCODE -eq 0) {
        & $python -m pip install --quiet --disable-pip-version-check --no-deps -r repair-agent.txt
    }
    if ($LASTEXITCODE -ne 0) { Stop-WithMessage 'Installation failed. Check your internet connection and try again.' }
    Set-Content -LiteralPath $installed -Value $build.version
}

if (-not (Test-Path -LiteralPath '.env')) { Copy-Item -LiteralPath '.env.example' -Destination '.env' }

# Test builds never use the prod data, even if this computer has a data folder configured.
if ($build.stage -ne 'prod') {
    $env:AI_WORKBENCH_DATA_DIR = Join-Path $env:LOCALAPPDATA $build.dataFolder
}

Write-Host "AI Workbench $($build.version) ($($build.stage)): http://127.0.0.1:$($build.port)"
Write-Host 'Keep this window open. Press Ctrl+C to stop.'
& $python -m uvicorn workbench.main:app --host 127.0.0.1 --port $build.port
exit $LASTEXITCODE
