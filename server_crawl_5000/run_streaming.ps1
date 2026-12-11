# Run in a VS Code PowerShell terminal. Windows sleep is inhibited while this process runs.
$ErrorActionPreference = "Stop"
$RepoRoot = Split-Path $PSScriptRoot -Parent
$VenvPython = Join-Path $PSScriptRoot ".venv\Scripts\python.exe"
if (-not (Test-Path -LiteralPath $VenvPython)) {
    throw "Run server_crawl_5000/setup_cuda.ps1 first."
}
if (-not ("SweRankSchoolPower" -as [type])) {
    Add-Type @'
using System.Runtime.InteropServices;
public static class SweRankSchoolPower {
    [DllImport("kernel32.dll")]
    public static extern uint SetThreadExecutionState(uint flags);
}
'@
}
$env:PYTHONUNBUFFERED = "1"
$env:PYTHONUTF8 = "1"
Push-Location $RepoRoot
$RunExit = 1
try {
    [void][SweRankSchoolPower]::SetThreadExecutionState([uint32]2147483649)
    & $VenvPython -u (Join-Path $PSScriptRoot "run_streaming.py") @args
    $RunExit = $LASTEXITCODE
} finally {
    [void][SweRankSchoolPower]::SetThreadExecutionState([uint32]2147483648)
    Pop-Location
}
exit $RunExit
