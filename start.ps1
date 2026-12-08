$ErrorActionPreference = 'Stop'
$projectRoot = Split-Path -Parent $MyInvocation.MyCommand.Path
$pythonConsole = Join-Path $projectRoot '.venv\Scripts\python.exe'
$pythonWindow = Join-Path $projectRoot '.venv\Scripts\pythonw.exe'
if (-not (Test-Path -LiteralPath $pythonConsole)) {
    throw 'Missing .venv. Run: python -m venv .venv, then .\.venv\Scripts\python.exe -m pip install -r requirements.txt'
}
if (-not (Test-Path -LiteralPath $pythonWindow)) {
    $pythonWindow = $pythonConsole
}
$entryPoint = Join-Path $projectRoot 'run.py'
# This is the interactive controller, not a background worker. pythonw.exe already
# suppresses the terminal; keeping its initial window hidden can obscure the GUI.
Start-Process -FilePath $pythonWindow -ArgumentList @('"' + $entryPoint + '"') -WorkingDirectory $projectRoot -WindowStyle Normal

