[CmdletBinding(DefaultParameterSetName = 'Generate')]
param(
    [Parameter(Mandatory, ParameterSetName = 'Save')]
    [switch]$SaveKey,

    [Parameter(ParameterSetName = 'Save')]
    [switch]$ReplaceKey,

    [Parameter(ParameterSetName = 'Generate')]
    [string]$ErnestoId,

    [Parameter(ParameterSetName = 'Generate')]
    [switch]$Preflight,

    [string]$CredentialPath
)

Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'

if ([Environment]::OSVersion.Platform -ne [PlatformID]::Win32NT) {
    throw 'Saving and loading a DPAPI-encrypted key requires Windows.'
}
if (-not $CredentialPath) {
    $CredentialPath = Join-Path ([Environment]::GetFolderPath('LocalApplicationData')) 'Audio\ElevenLabs\credential.clixml'
}
$CredentialPath = [IO.Path]::GetFullPath($CredentialPath)

if ($SaveKey) {
    $replacing = Test-Path -LiteralPath $CredentialPath -PathType Leaf
    if ($replacing -and -not $ReplaceKey) {
        Write-Output 'An ElevenLabs API key is already saved for this Windows account.'
        return
    }

    $secret = Read-Host 'Paste the ElevenLabs API key and press Enter' -AsSecureString
    $pending = $null
    try {
        if ($secret.Length -eq 0) {
            throw 'The API key is empty.'
        }
        $folder = [IO.Path]::GetDirectoryName($CredentialPath)
        $null = [IO.Directory]::CreateDirectory($folder)
        $pending = Join-Path $folder ('.elevenlabs-' + [guid]::NewGuid().ToString('N') + '.clixml')
        $credential = [pscredential]::new('ElevenLabs', $secret)
        Export-Clixml -LiteralPath $pending -InputObject $credential -NoClobber
        if ($replacing) {
            [IO.File]::Replace($pending, $CredentialPath, [NullString]::Value)
        } else {
            [IO.File]::Move($pending, $CredentialPath)
        }
    } finally {
        $secret.Dispose()
        if ($pending -and (Test-Path -LiteralPath $pending -PathType Leaf)) {
            Remove-Item -LiteralPath $pending
        }
    }
    Write-Output 'ElevenLabs API key saved for this Windows account.'
    return
}

$python = Join-Path $env:LOCALAPPDATA 'Programs\Python\Python312\python.exe'
$runner = Join-Path $PSScriptRoot 'elevenlabs.py'
$assets = Join-Path $PSScriptRoot '..\..\docs\reports\assets\asr_long_benchmark'
$runnerArgs = @()
if ($ErnestoId) {
    $runnerArgs += @('--ernesto-id', $ErnestoId)
}
if ($Preflight) {
    $runnerArgs += '--preflight'
} else {
    $runnerArgs += @('--reference', (Join-Path $assets 'reference.txt'), '--output', $assets)
}

$originalKey = [Environment]::GetEnvironmentVariable('ELEVENLABS_API_KEY', 'Process')
$credential = $null
try {
    if (-not $originalKey) {
        if (-not (Test-Path -LiteralPath $CredentialPath -PathType Leaf)) {
            throw 'Save the ElevenLabs API key once with run_elevenlabs.ps1 -SaveKey.'
        }
        $credential = Import-Clixml -LiteralPath $CredentialPath
        if ($credential -isnot [pscredential] -or $credential.Password.Length -eq 0) {
            throw 'The saved ElevenLabs credential has an invalid format.'
        }

        $env:ELEVENLABS_API_KEY = $credential.GetNetworkCredential().Password
    }
    & $python $runner @runnerArgs
    if ($LASTEXITCODE -ne 0) {
        throw "ElevenLabs runner exited with code $LASTEXITCODE."
    }
} finally {
    if ($null -ne $credential -and $credential -is [pscredential]) {
        $credential.Password.Dispose()
    }
    [Environment]::SetEnvironmentVariable('ELEVENLABS_API_KEY', $originalKey, 'Process')
}
