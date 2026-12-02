$ErrorActionPreference = 'Stop'
Set-StrictMode -Version Latest

# Run from the repository root on 64-bit Windows 10/11.
$Root = (Resolve-Path (Join-Path $PSScriptRoot '..')).Path
Set-Location $Root

Write-Host '== STONIC AI Windows installer build ==' -ForegroundColor Cyan

if (-not (Get-Command node -ErrorAction SilentlyContinue)) { throw 'Node.js 20+ is required. Install the current Node.js LTS, then reopen PowerShell.' }
if (-not (Get-Command npm -ErrorAction SilentlyContinue)) { throw 'npm was not found. Reinstall Node.js with npm included.' }
if (-not (Get-Command py -ErrorAction SilentlyContinue) -and -not (Get-Command python -ErrorAction SilentlyContinue)) { throw 'Python 3.11 x64 is required to freeze the backend. Install it and reopen PowerShell.' }

$PythonLauncher = if (Get-Command py -ErrorAction SilentlyContinue) { 'py' } else { 'python' }
if ($PythonLauncher -eq 'py') {
  & py -3.11 --version
  if ($LASTEXITCODE -ne 0) { throw 'Python 3.11 was not found through the Windows py launcher.' }
  & py -3.11 -m venv .release-venv
} else {
  & python --version
  & python -m venv .release-venv
}
if ($LASTEXITCODE -ne 0) { throw 'Could not create the release Python environment.' }
$Py = (Resolve-Path '.release-venv\Scripts\python.exe').Path

Write-Host 'Installing backend dependencies and PyInstaller...'
& $Py -m pip install --upgrade pip
if ($LASTEXITCODE -ne 0) { throw 'pip upgrade failed.' }
& $Py -m pip install -r backend\requirements-windows.txt pyinstaller
if ($LASTEXITCODE -ne 0) { throw 'Backend dependency installation failed.' }

Write-Host 'Installing locked Node dependencies...'
npm ci
if ($LASTEXITCODE -ne 0) { throw 'npm ci failed.' }

Write-Host 'Running type checks and UI tests...'
npm run typecheck
if ($LASTEXITCODE -ne 0) { throw 'TypeScript checks failed.' }
npm test
if ($LASTEXITCODE -ne 0) { throw 'UI tests failed.' }

Write-Host 'Building renderer and Electron shell...'
npm run build:renderer
if ($LASTEXITCODE -ne 0) { throw 'Renderer build failed.' }
npm run build:electron
if ($LASTEXITCODE -ne 0) { throw 'Electron build failed.' }

Write-Host 'Freezing the Python agent for Windows...'
$env:PATH = "$(Split-Path $Py);$env:PATH"
& $Py -m PyInstaller --noconfirm --clean --onedir --name stonic-agent --distpath dist-agent --workpath build\pyinstaller --specpath build\pyinstaller --paths backend --collect-all google.genai --collect-all numpy --hidden-import stonic_agent.gen1_api --hidden-import stonic_agent.voice_live backend\run_agent.py
if ($LASTEXITCODE -ne 0) { throw 'PyInstaller failed.' }
if (-not (Test-Path 'dist-agent\stonic-agent\stonic-agent.exe')) { throw 'Expected backend executable was not created at dist-agent\stonic-agent\stonic-agent.exe.' }

Write-Host 'Building the NSIS installer...'
npx electron-builder --win nsis
if ($LASTEXITCODE -ne 0) { throw 'electron-builder failed.' }

Write-Host ''
Write-Host 'Build completed. Installer artifacts:' -ForegroundColor Green
Get-ChildItem release -File | Select-Object Name, Length, LastWriteTime | Format-Table -AutoSize
Write-Host 'Before publishing, install the generated setup.exe on a clean Windows account and test launch, Stop/Start AI, voice, PC control, and upgrade/uninstall data retention.' -ForegroundColor Yellow
