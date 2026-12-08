$ErrorActionPreference = "Stop"
$Root = Split-Path -Parent (Split-Path -Parent $MyInvocation.MyCommand.Path)
Set-Location $Root
if (-not (Test-Path "venv2\Scripts\python.exe")) {
  py -m venv venv2
}
$Py = Join-Path $Root "venv2\Scripts\python.exe"
# v1.0 needs the mcp 2.x SDK (MCPServer). Uses a public PyPI index; override
# with `-i` if you need a local mirror.
& $Py -m pip install --upgrade pip
& $Py -m pip install -r requirements.txt
& $Py -c "import mcp; print('mcp import OK', mcp.__version__)"
Write-Host "DEPLOY_WIN_DONE"
