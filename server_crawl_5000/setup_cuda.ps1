param([string]$Python = "py")
$ErrorActionPreference = "Stop"
$Venv = Join-Path $PSScriptRoot ".venv"
$Exe = Join-Path $Venv "Scripts\python.exe"
$Root = Split-Path $PSScriptRoot -Parent
# Never mutate an environment while its crawler is running.
$LockPath = Join-Path $PSScriptRoot "runtime\runner.lock"
if (Test-Path $LockPath) {
    try { $Lock = [IO.File]::Open($LockPath, 'Open', 'ReadWrite', 'None'); $Lock.Lock(0,1); $Lock.Unlock(0,1); $Lock.Dispose() }
    catch { throw "Stop the current crawler before changing the Python environment." }
}
& nvidia-smi
if ($LASTEXITCODE -ne 0) { throw "NVIDIA driver/GPU unavailable." }
if (-not (Test-Path $Exe)) {
    if ((Split-Path $Python -Leaf) -in @("py","py.exe")) { & $Python -3.11 -m venv $Venv }
    else { & $Python -m venv $Venv }
    if ($LASTEXITCODE -ne 0) { throw "Python 3.11 venv creation failed." }
}
& $Exe -c "import sys; assert sys.version_info[:2]==(3,11)"
if ($LASTEXITCODE -ne 0) { throw "Python 3.11 required." }
& $Exe -m pip install --no-cache-dir --upgrade pip
if ($LASTEXITCODE -ne 0) { throw "pip upgrade failed." }
& $Exe -m pip install --no-cache-dir "torch==2.7.1" --index-url https://download.pytorch.org/whl/cu128
if ($LASTEXITCODE -ne 0) { throw "CUDA PyTorch installation failed." }
& $Exe -m pip install --no-cache-dir -r (Join-Path $PSScriptRoot "requirements.txt")
if ($LASTEXITCODE -ne 0) { throw "Dependency setup failed." }
& $Exe -m pip check
if ($LASTEXITCODE -ne 0) { throw "Dependency conflict." }
& $Exe -c "import torch; assert torch.cuda.is_available(); a=torch.ones((32,32),device='cuda'); assert (a@a).sum().item()==32768; print(torch.__version__,torch.version.cuda,torch.cuda.get_device_name(0),torch.cuda.get_device_capability(0))"
if ($LASTEXITCODE -ne 0) { throw "CUDA kernel test failed. Check Blackwell-compatible NVIDIA driver." }
Write-Host "CUDA setup passed. Run run_streaming.ps1 --check-only --model-smoke."
