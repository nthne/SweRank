param([string]$Python = "py")
$ErrorActionPreference = "Stop"
$RepoRoot = Split-Path $PSScriptRoot -Parent
$VenvPython = Join-Path $PSScriptRoot ".venv\Scripts\python.exe"
Push-Location $RepoRoot
try {
    & git --version
    if ($LASTEXITCODE -ne 0) { throw "Install Git for Windows first." }
    # The runner also enables long paths for its temporary repository clones.
    & git config --local core.longpaths true
    if (-not (Test-Path -LiteralPath $VenvPython)) {
        if ((Split-Path $Python -Leaf) -in @("py", "py.exe")) {
            & $Python -3.11 -m venv (Join-Path $PSScriptRoot ".venv")
        } else {
            & $Python -c "import sys; assert sys.version_info[:2] == (3, 11), 'Python 3.11 is required'"
            if ($LASTEXITCODE -ne 0) { throw "Use Python 3.11." }
            & $Python -m venv (Join-Path $PSScriptRoot ".venv")
        }
        if ($LASTEXITCODE -ne 0) { throw "Could not create the Python 3.11 virtual environment." }
    }
    & $VenvPython -m pip install --upgrade pip
    if ($LASTEXITCODE -ne 0) { throw "pip setup failed." }
    & $VenvPython -m pip install torch==2.6.0 --index-url https://download.pytorch.org/whl/cpu
    if ($LASTEXITCODE -ne 0) { throw "CPU PyTorch installation failed." }
    & $VenvPython -m pip install -r (Join-Path $PSScriptRoot "requirements.txt")
    if ($LASTEXITCODE -ne 0) { throw "Dependency installation failed." }
    if (-not (Test-Path -LiteralPath (Join-Path $RepoRoot ".env"))) {
        Copy-Item -LiteralPath (Join-Path $RepoRoot ".env.example") -Destination (Join-Path $RepoRoot ".env")
        Write-Host "Edit .env and set GITHUB_TOKEN before running the crawler."
    }
    Write-Host "Setup complete. Next: powershell -ExecutionPolicy Bypass -File server_crawl_5000/run.ps1 --check-only"
} finally {
    Pop-Location
}
