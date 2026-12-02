# One-time developer setup on Windows 10/11 (PowerShell). Requires Node 20+ and Python 3.11+ on PATH.
$ErrorActionPreference = "Stop"
python -m venv backend\.venv; & backend\.venv\Scripts\python -m pip install -U pip
& backend\.venv\Scripts\python -m pip install -r backend\requirements-dev.txt
npm install
$env:STONIC_PYTHON = (Resolve-Path backend\.venv\Scripts\python.exe).Path
Write-Host "Setup done. Run:  `$env:STONIC_PYTHON='$env:STONIC_PYTHON'; npm start"
