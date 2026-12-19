# Install Jarvis for the current user (no admin rights needed).
#   powershell -ExecutionPolicy Bypass -File install.ps1            # venv + packages + .env + models check
#   powershell -ExecutionPolicy Bypass -File install.ps1 -Startup   # also start Jarvis (voice) at sign-in
#   powershell -ExecutionPolicy Bypass -File install.ps1 -Minimal   # text mode only, no voice/memory/UI/browser extras
param([switch]$Startup, [switch]$Minimal)
$ErrorActionPreference = "Stop"
Set-Location $PSScriptRoot

$python = Get-Command py -ErrorAction SilentlyContinue
if ($python) { $py = @("py", "-3.12") } else { $py = @("python") }

if (-not (Test-Path ".venv\Scripts\python.exe")) {
    Write-Host "Creating virtual environment..."
    & $py[0] $py[1..9] -m venv .venv
}
$venv = ".venv\Scripts\python.exe"
& $venv -m pip install --quiet --upgrade pip

$extras = if ($Minimal) { "" } else { "[voice,memory,ui,browser,calendar,speaker,app]" }
Write-Host "Installing Jarvis$extras ..."
& $venv -m pip install --quiet -e ".$extras"

if (-not (Test-Path ".env")) {
    Copy-Item ".env.example" ".env"
    Write-Host "Created .env from .env.example: add your GROQ_API_KEY there (or set LOCAL_ONLY=1 to use only Ollama)."
}

if ($Startup) {
    & ".venv\Scripts\jarvis.exe" --startup on
}

Write-Host ""
Write-Host "Done. Try:"
Write-Host "  .venv\Scripts\jarvis.exe --health      # check the language models"
Write-Host "  .venv\Scripts\jarvis.exe               # type requests"
Write-Host "  .venv\Scripts\jarvis.exe --voice       # say 'Hey Jarvis' or press Ctrl+Alt+J"
Write-Host "  .venv\Scripts\jarvis.exe --settings    # change settings"
