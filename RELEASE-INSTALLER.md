# STONIC AI — Windows installer build

Build the installer on a **64-bit Windows 10/11 machine**. The Python agent must be frozen on Windows; a Linux-built PyInstaller executable cannot be shipped as a Windows executable.

## Prerequisites

- Node.js 20 or newer (npm included)
- Python 3.11 x64 available through `py -3.11`
- Internet access for npm and pip dependencies

## Build

Open PowerShell in the project root and run:

```powershell
Set-ExecutionPolicy -Scope Process Bypass
.\scripts\build-windows-installer.ps1
```

The script installs a clean release Python environment, installs the locked Node dependencies, runs TypeScript/UI checks, builds the renderer and Electron shell, freezes the backend into `dist-agent\stonic-agent`, and asks Electron Builder to create an NSIS installer in `release\`.

## Release checks

The script producing an installer is not itself proof of release readiness. Install the generated setup executable on a clean Windows user account and verify launch, Start/Stop AI, model provider setup, Gemini Live with a real key, PC control permissions, Visual Hub rendering, deep research/sub-agent behavior, update installation, and user-data retention. The installer is unsigned unless you configure code signing; Windows SmartScreen may show an unknown-publisher warning.

## Packaging fixes included

- PyInstaller output path now matches the `electron-builder` `extraResources` path (`dist-agent\stonic-agent`).
- `google-genai` is declared because the Gemini Live backend imports it at runtime.
