[CmdletBinding()]
param(
    [Parameter(Mandatory = $true, Position = 0)]
    [ValidateSet('init', 'issue', 'issue-offline', 'list', 'revoke', 'reset-device', 'serve')]
    [string]$Action,
    [string]$DataDir,
    [string]$Python,
    [ValidateRange(1, 36500)][int]$Days = 30,
    [string]$ExpiresAt,
    [ValidateRange(1, 1000)][int]$MaxDevices = 1,
    [string]$Plan = 'standard',
    [string]$LicenseId,
    [string]$DeviceId,
    [switch]$AllDevices,
    [string]$OutputFile,
    [string]$BindAddress = '127.0.0.1',
    [ValidateRange(1, 65535)][int]$Port = 8766,
    [ValidateRange(60, 604800)][int]$LeaseSeconds = 86400,
    [ValidateRange(1, 604799)][int]$RefreshSeconds = 14400,
    [string]$TlsCert,
    [string]$TlsKey
)

Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'
$projectRoot = [IO.Path]::GetFullPath((Join-Path $PSScriptRoot '..'))
if ([string]::IsNullOrWhiteSpace($DataDir)) {
    $DataDir = Join-Path (Split-Path $projectRoot -Parent) 'lushi-licensing-private'
}
$privateRoot = [IO.Path]::GetFullPath($DataDir)
$projectPrefix = $projectRoot.TrimEnd([char[]]'\/') + [IO.Path]::DirectorySeparatorChar
if ($privateRoot.Equals($projectRoot, [StringComparison]::OrdinalIgnoreCase) -or
    $privateRoot.StartsWith($projectPrefix, [StringComparison]::OrdinalIgnoreCase)) {
    throw 'The private licensing directory must be outside the project/client distribution.'
}
if ([string]::IsNullOrWhiteSpace($Python)) {
    $Python = Join-Path $projectRoot '.venv\Scripts\python.exe'
    if (-not (Test-Path -LiteralPath $Python -PathType Leaf)) {
        $Python = (Get-Command python -ErrorAction Stop).Source
    }
}
if (-not (Test-Path -LiteralPath $Python -PathType Leaf)) {
    throw 'Python executable was not found. Supply -Python with an absolute path.'
}

$adminArgs = @('-X', 'utf8', '-m', 'license_server', '--data-dir', $privateRoot, $Action)
if ($Action -in @('issue', 'issue-offline')) {
    if ($ExpiresAt) { $adminArgs += @('--expires-at', $ExpiresAt) }
    else { $adminArgs += @('--days', [string]$Days) }
    $adminArgs += @('--plan', $Plan)
}
switch ($Action) {
    'issue' {
        $adminArgs += @('--max-devices', [string]$MaxDevices)
    }
    'issue-offline' {
        if ($DeviceId -cnotmatch '^[0-9a-f]{64}$') { throw 'Copy the recipient device number from the client.' }
        if ($MaxDevices -ne 1) { throw 'An offline authorization file is issued to one device.' }
        $adminArgs += @('--device-id', $DeviceId)
        if ($OutputFile) { $adminArgs += @('--output', $OutputFile) }
    }
    'list' {
        if ($LicenseId) { $adminArgs += @('--license-id', $LicenseId) }
    }
    'revoke' {
        if (-not $LicenseId) { throw 'revoke requires -LicenseId.' }
        $adminArgs += $LicenseId
    }
    'reset-device' {
        if (-not $LicenseId) { throw 'reset-device requires -LicenseId.' }
        if (([bool]$DeviceId) -eq ([bool]$AllDevices)) {
            throw 'Choose exactly one of -DeviceId or -AllDevices.'
        }
        $adminArgs += $LicenseId
        if ($AllDevices) { $adminArgs += '--all' }
        else { $adminArgs += @('--device-id', $DeviceId) }
    }
    'serve' {
        if ($RefreshSeconds -ge $LeaseSeconds) { throw '-RefreshSeconds must be smaller than -LeaseSeconds.' }
        $adminArgs += @('--host', $BindAddress, '--port', [string]$Port,
                        '--lease-seconds', [string]$LeaseSeconds, '--refresh-seconds', [string]$RefreshSeconds)
        if ($TlsCert) { $adminArgs += @('--tls-cert', $TlsCert) }
        if ($TlsKey) { $adminArgs += @('--tls-key', $TlsKey) }
    }
}

$ownerStream = $null
$ownerPath = $null
if ($Action -eq 'issue') {
    if (-not $OutputFile) {
        $stamp = Get-Date -Format 'yyyyMMdd-HHmmss'
        $suffix = [Guid]::NewGuid().ToString('N').Substring(0, 8)
        $OutputFile = Join-Path $privateRoot "issued\license-$stamp-$suffix.json"
    } elseif (-not [IO.Path]::IsPathRooted($OutputFile)) {
        $OutputFile = Join-Path $privateRoot $OutputFile
    }
    $ownerPath = [IO.Path]::GetFullPath($OutputFile)
    $privatePrefix = $privateRoot.TrimEnd([char[]]'\/') + [IO.Path]::DirectorySeparatorChar
    if (-not $ownerPath.StartsWith($privatePrefix, [StringComparison]::OrdinalIgnoreCase)) {
        throw 'Issued plaintext keys may be saved only inside the private licensing directory.'
    }
    [IO.Directory]::CreateDirectory([IO.Path]::GetDirectoryName($ownerPath)) | Out-Null
    # Reserve the output file before issuing. Existing owner files are never overwritten.
    $ownerStream = [IO.File]::Open($ownerPath, [IO.FileMode]::CreateNew, [IO.FileAccess]::Write, [IO.FileShare]::None)
}

Push-Location -LiteralPath $projectRoot
try {
    if ($Action -eq 'serve') {
        # Foreground owner process: Ctrl+C stops the local API; no secret is printed.
        & $Python @adminArgs
        if ($LASTEXITCODE -ne 0) { throw "Licensing service exited with code $LASTEXITCODE." }
    } else {
        # Capture all subprocess output; an issue response contains the only plaintext code.
        $captured = & $Python @adminArgs 2>&1
        $exitCode = $LASTEXITCODE
        if ($exitCode -ne 0) {
            throw "License administrator command '$Action' failed (exit $exitCode). No credentials were logged."
        }
        $raw = ($captured | ForEach-Object { [string]$_ }) -join [Environment]::NewLine
        if ($Action -eq 'issue') {
            $issued = $raw | ConvertFrom-Json
            if ($issued.activation_code -notmatch '^LS1-[A-Za-z0-9_-]{43}$') {
                throw 'Unexpected issuer response; no credential was printed.'
            }
            $encoded = [Text.UTF8Encoding]::new($false).GetBytes($raw + [Environment]::NewLine)
            $ownerStream.Write($encoded, 0, $encoded.Length)
            $ownerStream.Flush($true)
            [pscustomobject]@{
                license_id = $issued.license_id
                expires_at = $issued.expires_at
                max_devices = $issued.max_devices
                owner_file = $ownerPath
                note = 'Plaintext activation code saved only to owner_file; do not include it in the client package.'
            } | ConvertTo-Json
        } else {
            # Offline issuance also returns only metadata. The credential stays in its file.
            Write-Output $raw
        }
    }
} finally {
    if ($ownerStream) { $ownerStream.Dispose() }
    Pop-Location
}
