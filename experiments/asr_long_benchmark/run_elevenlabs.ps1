[CmdletBinding(DefaultParameterSetName = 'Generate')]
param(
    [Parameter(Mandatory, ParameterSetName = 'Save')]
    [switch]$SaveKey,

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

if ($SaveKey) {
    if (Test-Path -LiteralPath $CredentialPath) {
        Write-Output 'An ElevenLabs API key is already saved for this Windows account.'
        return
    }

    $secret = Read-Host 'Paste the ElevenLabs API key and press Enter' -AsSecureString
    try {
        if ($secret.Length -eq 0) {
            throw 'The API key is empty.'
        }
        $null = [IO.Directory]::CreateDirectory([IO.Path]::GetDirectoryName([IO.Path]::GetFullPath($CredentialPath)))
        $credential = [pscredential]::new('ElevenLabs', $secret)
        Export-Clixml -LiteralPath $CredentialPath -InputObject $credential -NoClobber
    } finally {
        $secret.Dispose()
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
