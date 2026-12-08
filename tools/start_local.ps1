[CmdletBinding()]
param(
    [string]$DataDir,
    [string]$BundleExe,
    [switch]$ServerOnly,
    [switch]$DryRun
)

Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'
$projectRoot = [IO.Path]::GetFullPath((Join-Path $PSScriptRoot '..'))
$python = Join-Path $projectRoot '.venv\Scripts\python.exe'
if (-not (Test-Path -LiteralPath $python -PathType Leaf)) { throw 'Owner Python environment is missing; install project requirements first.' }
$clientRoot = $projectRoot
if ($BundleExe) {
    $BundleExe = [IO.Path]::GetFullPath($BundleExe)
    if (-not (Test-Path -LiteralPath $BundleExe -PathType Leaf) -or [IO.Path]::GetExtension($BundleExe) -ne '.exe') {
        throw '-BundleExe must refer to an existing client executable.'
    }
    $clientRoot = Split-Path $BundleExe -Parent
}
$clientConfig = Join-Path $clientRoot 'license-config.json'
if (-not (Test-Path -LiteralPath $clientConfig -PathType Leaf)) { throw 'Client public license-config.json is missing.' }

function Open-LushiClient {
    if ($BundleExe) {
        Start-Process -FilePath $BundleExe -WorkingDirectory $clientRoot -WindowStyle Normal
        return
    }
    $pythonWindow = Join-Path $projectRoot '.venv\Scripts\pythonw.exe'
    if (-not (Test-Path -LiteralPath $pythonWindow -PathType Leaf)) { throw 'pythonw.exe is missing.' }
    Start-Process -FilePath $pythonWindow -ArgumentList @('"' + (Join-Path $projectRoot 'run.py') + '"') `
                  -WorkingDirectory $projectRoot -WindowStyle Normal
}

if (-not $ServerOnly -and -not $DryRun) {
    $offlineCheck = @'
import sys
from pathlib import Path
from lushi.licensing import LicenseError, LicenseManager, OFFLINE_LEASE_VERSION
root = Path(sys.argv[1])
try:
    claims = LicenseManager(root / 'license-config.json', root / 'runtime/license.json').require_valid()
except LicenseError:
    pass
else:
    if claims['v'] == OFFLINE_LEASE_VERSION:
        print('OFFLINE_AUTHORIZATION_OK')
'@
    Push-Location -LiteralPath $projectRoot
    try { $offlineResult = & $python '-X' 'utf8' '-c' $offlineCheck $clientRoot 2>&1 }
    finally { Pop-Location }
    if ($LASTEXITCODE -eq 0 -and ($offlineResult -join '') -eq 'OFFLINE_AUTHORIZATION_OK') {
        Open-LushiClient
        [pscustomobject]@{ service = 'offline'; process_id = $null; gui_started = $true } | ConvertTo-Json
        return
    }
}

if (-not $DataDir) { $DataDir = Join-Path (Split-Path $projectRoot -Parent) 'lushi-licensing-private' }
$privateRoot = [IO.Path]::GetFullPath($DataDir).TrimEnd([char[]]'\/')
$projectPrefix = $projectRoot.TrimEnd([char[]]'\/') + [IO.Path]::DirectorySeparatorChar
if ($privateRoot.Equals($projectRoot, [StringComparison]::OrdinalIgnoreCase) -or
    $privateRoot.StartsWith($projectPrefix, [StringComparison]::OrdinalIgnoreCase)) {
    throw 'The owner licensing directory must remain outside the project and client distribution.'
}
foreach ($required in @('private_key.pem', 'public-key.json', 'licenses.sqlite3')) {
    if (-not (Test-Path -LiteralPath (Join-Path $privateRoot $required) -PathType Leaf)) {
        throw 'Licensing data is not initialized. This launcher never creates or replaces signing keys. See docs/licensing-server.md.'
    }
}

# Read the owner's key only inside the local issuer library. The comparison emits
# neither private material, activation codes, database rows nor a lease.
$preflightCode = @'
import json, sys
from pathlib import Path
from lushi.licensing import LicenseManager
from license_server.protocol import load_private_key, public_key_string
from license_server.service import LicenseService
try:
    owner, config_path = map(Path, sys.argv[1:3])
    public = json.loads((owner / 'public-key.json').read_text(encoding='utf-8'))
    config = json.loads(config_path.read_text(encoding='utf-8-sig'))
    verified = LicenseManager(config_path=config_path)._config()
    if verified['server_url'] != 'http://127.0.0.1:8766':
        raise ValueError('This owner launcher requires the local 127.0.0.1:8766 service URL')
    key = load_private_key(owner / 'private_key.pem')
    if public['public_key'] != config['public_key'] or public_key_string(key) != config['public_key']:
        raise ValueError('Owner signing identity does not match the client issuer')
    LicenseService(owner / 'licenses.sqlite3', key)
    print('OWNER_PREFLIGHT_OK')
except Exception:
    print('OWNER_PREFLIGHT_FAILED')
    raise SystemExit(1)
'@
Push-Location -LiteralPath $projectRoot
try {
    $preflightResult = & $python '-X' 'utf8' '-c' $preflightCode $privateRoot $clientConfig 2>&1
    if ($LASTEXITCODE -ne 0 -or ($preflightResult -join '') -ne 'OWNER_PREFLIGHT_OK') {
        throw 'Owner preflight failed: key/public config mismatch, invalid database, or unavailable dependencies. No keys were printed.'
    }
} finally { Pop-Location }

function Test-LicenseHealth {
    $response = $null
    try {
        $req = [Net.HttpWebRequest]::Create('http://127.0.0.1:8766/health')
        $req.Proxy = $null
        $req.Timeout = 1500
        $req.ReadWriteTimeout = 1500
        $req.AllowAutoRedirect = $false
        $response = $req.GetResponse()
        if ([int]$response.StatusCode -ne 200 -or $response.Headers['Server'] -notlike 'LushiLicense/1*') { return $false }
        $reader = [IO.StreamReader]::new($response.GetResponseStream())
        try { $body = $reader.ReadToEnd() | ConvertFrom-Json } finally { $reader.Dispose() }
        return $body.status -eq 'ok' -and $body.protocol -eq 1 -and
               ($body.PSObject.Properties.Name -contains 'lease_versions') -and ($body.lease_versions -contains 2)
    } catch { return $false }
    finally { if ($response) { $response.Dispose() } }
}

function Get-OwnedListener {
    $listeners = @(Get-NetTCPConnection -LocalPort 8766 -State Listen -ErrorAction SilentlyContinue)
    if (-not $listeners.Count) { return $null }
    $pids = @($listeners | Select-Object -ExpandProperty OwningProcess -Unique)
    if ($pids.Count -ne 1 -or @($listeners | Where-Object { $_.LocalAddress -ne '127.0.0.1' }).Count) {
        throw 'Port 8766 is owned by an unexpected listener; the launcher will not replace or stop it.'
    }
    $serverProcess = Get-CimInstance Win32_Process -Filter "ProcessId = $($pids[0])"
    $command = [string]$serverProcess.CommandLine
    $escapedRoot = [regex]::Escape($privateRoot)
    $dataPattern = '--data-dir\s+(?:"' + $escapedRoot + '"|' + $escapedRoot + ')(?=\s|$)'
    if ($command -notmatch '(?i)(?:^|\s)-m\s+license_server(?:\s|$)' -or
        $command -notmatch $dataPattern -or
        ($command -match '--host(?:\s|=)' -and $command -notmatch '--host\s+127\.0\.0\.1(?:\s|$)') -or
        $command -notmatch '--port\s+8766(?:\s|$)') {
        throw 'Port 8766 is not the configured local issuer process. Resolve the port conflict manually.'
    }
    return [int]$pids[0]
}

$mutex = [Threading.Mutex]::new($false, 'Local\LushiOwnerLicense8766')
$locked = $false
$serverPid = $null
$state = 'reused'
try {
    try { $locked = $mutex.WaitOne(20000) } catch [Threading.AbandonedMutexException] { $locked = $true }
    if (-not $locked) { throw 'Another local launcher is still starting the issuer; retry shortly.' }
    $serverPid = Get-OwnedListener
    if ($serverPid) {
        if (-not (Test-LicenseHealth)) { throw 'The existing local issuer did not report offline activation support. Restart it with this version.' }
    } elseif ($DryRun) {
        $state = 'would-start'
    } else {
        $logRoot = Join-Path $privateRoot 'logs'
        [IO.Directory]::CreateDirectory($logRoot) | Out-Null
        $stamp = (Get-Date -Format 'yyyyMMdd-HHmmss') + '-' + [Guid]::NewGuid().ToString('N').Substring(0, 6)
        $stdout = Join-Path $logRoot "service-$stamp.stdout.log"
        $stderr = Join-Path $logRoot "service-$stamp.stderr.log"
        $argsList = @('-X', 'utf8', '-m', 'license_server', '--data-dir', ('"' + $privateRoot + '"'),
                      'serve', '--host', '127.0.0.1', '--port', '8766')
        $started = Start-Process -FilePath $python -ArgumentList $argsList -WorkingDirectory $projectRoot -WindowStyle Hidden `
                                -RedirectStandardOutput $stdout -RedirectStandardError $stderr -PassThru
        $deadline = [DateTime]::UtcNow.AddSeconds(20)
        do {
            Start-Sleep -Milliseconds 250
            if (Test-LicenseHealth) {
                $serverPid = Get-OwnedListener
                if ($serverPid) { break }
            }
            $started.Refresh()
            if ($started.HasExited) { throw "Local issuer exited before becoming ready. Inspect private logs in $logRoot." }
        } while ([DateTime]::UtcNow -lt $deadline)
        if (-not $serverPid) { throw "Local issuer did not become ready. Inspect private logs in $logRoot; no GUI was launched." }
        $state = 'started'
    }
} finally {
    if ($locked) { $mutex.ReleaseMutex() }
    $mutex.Dispose()
}

if (-not $ServerOnly -and -not $DryRun) {
    Open-LushiClient
}
[pscustomobject]@{ service = $state; process_id = $serverPid; url = 'http://127.0.0.1:8766';
                  dry_run = [bool]$DryRun; gui_started = -not $ServerOnly -and -not $DryRun } | ConvertTo-Json
