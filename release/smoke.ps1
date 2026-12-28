# Installs and starts a package the way a person would, checks it, then stops it.
# Everything it writes goes to a temporary folder, so real data is never touched.
param([Parameter(Mandatory)][string]$Folder)
$ErrorActionPreference = 'Stop'
$work = Join-Path ([IO.Path]::GetTempPath()) "workbench-smoke-$PID"
$copy = Join-Path $work 'package'
$decoy = Join-Path $work 'configured-elsewhere'
$local = Join-Path $work 'local'
New-Item -ItemType Directory -Force $work, $local | Out-Null
Copy-Item -Recurse -LiteralPath $Folder -Destination $copy
$build = Get-Content -Raw -LiteralPath (Join-Path $copy 'stage.json') | ConvertFrom-Json
$url = "http://127.0.0.1:$($build.port)"

$saved = $env:LOCALAPPDATA, $env:PIP_CACHE_DIR, $env:AI_WORKBENCH_DATA_DIR
$env:PIP_CACHE_DIR = Join-Path $env:LOCALAPPDATA 'pip\Cache'
$env:LOCALAPPDATA = $local
# A test build must ignore a configured data folder; prod is allowed to use it.
$env:AI_WORKBENCH_DATA_DIR = if ($build.stage -eq 'prod') { $null } else { $decoy }

$process = $null
$failure = $null
try {
    $process = Start-Process powershell -PassThru -NoNewWindow `
        -ArgumentList '-NoProfile', '-ExecutionPolicy', 'Bypass', '-File', "`"$copy\start.ps1`"" `
        -RedirectStandardOutput "$work\out.txt" -RedirectStandardError "$work\err.txt"
    $null = $process.Handle
    $deadline = (Get-Date).AddMinutes(5)
    $healthy = $false
    while (-not $healthy) {
        if ($process.HasExited) { throw "The app stopped with exit code $($process.ExitCode)." }
        if ((Get-Date) -gt $deadline) { throw 'The app was not ready within 5 minutes.' }
        try { $healthy = (Invoke-RestMethod "$url/api/health" -TimeoutSec 3).status -eq 'ok' }
        catch { Start-Sleep -Milliseconds 500 }
    }
    foreach ($path in '/', '/static/app.js', '/static/styles.css', '/api/ai/providers') {
        $status = (Invoke-WebRequest "$url$path" -UseBasicParsing -TimeoutSec 30).StatusCode
        if ($status -ne 200) { throw "$path returned $status." }
    }
    & "$copy\.venv\Scripts\python.exe" -c 'from workbench import repair_agent as agent; assert agent.installed(); agent._mini_swe_agent()'
    if ($LASTEXITCODE -ne 0) { throw 'The repair agent cannot be used in this package.' }
    $database = Join-Path $local "$($build.dataFolder)\workbench.sqlite3"
    if (-not (Test-Path -LiteralPath $database)) { throw "No data was written to $database." }
    if (Test-Path -LiteralPath $decoy) { throw 'The build used a data folder that belongs to another copy.' }
} catch {
    $failure = $_.Exception.Message
} finally {
    if ($process -and -not $process.HasExited) { taskkill.exe /PID $process.Id /T /F | Out-Null }
    $env:LOCALAPPDATA, $env:PIP_CACHE_DIR, $env:AI_WORKBENCH_DATA_DIR = $saved
}

if ($failure) {
    Get-Content "$work\out.txt", "$work\err.txt" -ErrorAction SilentlyContinue | Write-Host
    Write-Host "FAILED: $failure"
    exit 1
}
Start-Sleep -Seconds 1
Remove-Item -Recurse -Force -LiteralPath $work -ErrorAction SilentlyContinue
Write-Host "OK: $($build.stage) $($build.version) starts and keeps its data in $($build.dataFolder)."
