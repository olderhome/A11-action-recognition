param(
    [string]$Device = "auto"
)

$ErrorActionPreference = "Stop"
$projectRoot = Split-Path -Parent $MyInvocation.MyCommand.Path
& (Join-Path $projectRoot "run_comparison_app.ps1") `
    -Device $Device `
    -Page dataset
