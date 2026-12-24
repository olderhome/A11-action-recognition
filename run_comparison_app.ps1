param(
    [string]$Device = "auto",
    [ValidateSet("dashboard", "live", "dataset", "memory")]
    [string]$Page = "dashboard"
)

$ErrorActionPreference = "Stop"

$projectRoot = Split-Path -Parent $MyInvocation.MyCommand.Path
. (Join-Path $projectRoot "a11_env.ps1")
$python = Resolve-A11Python -ProjectRoot $projectRoot
$app = Join-Path $projectRoot "mmaction2-main\a11_tools\comparison_app.py"
$logDir = Join-Path $projectRoot "outputs\comparison_server"
$pidFile = Join-Path $logDir "server.pid"
$baseUrl = "http://127.0.0.1:7860"
$pagePath = switch ($Page) {
    "live" { "/live" }
    "dataset" { "/dataset" }
    "memory" { "/memory" }
    default { "/" }
}
$url = "$baseUrl$pagePath"

New-Item -ItemType Directory -Force -Path $logDir | Out-Null

$running = Test-NetConnection -ComputerName 127.0.0.1 -Port 7860 `
    -InformationLevel Quiet -WarningAction SilentlyContinue

if (-not $running) {
    $process = Start-Process `
        -FilePath $python `
        -ArgumentList @(
            "-X", "utf8", $app,
            "--host", "127.0.0.1",
            "--port", "7860",
            "--device", $Device
        ) `
        -WorkingDirectory $projectRoot `
        -WindowStyle Hidden `
        -RedirectStandardOutput (Join-Path $logDir "server.log") `
        -RedirectStandardError (Join-Path $logDir "server.err") `
        -PassThru
    Set-Content -LiteralPath $pidFile -Value $process.Id -Encoding ascii
}

$ready = $false
for ($attempt = 0; $attempt -lt 30; $attempt++) {
    try {
        $health = Invoke-RestMethod -Uri "$baseUrl/api/health" -TimeoutSec 2
        if ($health.ok) {
            $ready = $true
            break
        }
    } catch {
        Start-Sleep -Milliseconds 500
    }
}

if (-not $ready) {
    throw "Comparison app did not start. Check $logDir\server.err"
}

Start-Process $url
Write-Host "Comparison app: $url"
Write-Host "GPU: $($health.gpu)"
