$ErrorActionPreference = "Stop"
$Root = Split-Path -Parent (Split-Path -Parent $MyInvocation.MyCommand.Path)
$Sample = Join-Path $Root "sample_project"
# Default to the bundled sample project root; override with a
# comma-separated list of absolute paths via the environment.
$env:GEMINI_HANDS_ALLOWED_ROOTS = $Sample
# Public tunnel domain allowed through the server's DNS-rebinding / origin
# checks. Read from the process environment so no tunnel URL is hardcoded.
# Keep a commented example for reference:
#   $env:GEMINI_HANDS_ALLOWED_HOSTS = "<your-tunnel-domain>.trycloudflare.com"
$env:GEMINI_HANDS_ALLOWED_HOSTS = $env:GEMINI_HANDS_ALLOWED_HOSTS
$Py = Join-Path $Root "venv\Scripts\python.exe"
$Server = Join-Path $Root "server\gemini_hands_mcp.py"
Write-Host "ALLOWED_ROOTS=$Sample"
& $Py $Server
