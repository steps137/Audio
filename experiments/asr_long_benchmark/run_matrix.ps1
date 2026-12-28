param(
    [Parameter(Mandatory = $true)] [string]$Python,
    [string]$ModelRoot = 'D:\AI\models',
    [string[]]$Voices = @('english_us', 'english_indian_accent', 'nastasia', 'ernesto'),
    [string]$Artifacts = 'docs/reports/assets/asr_long_benchmark'
)

Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'

$orderedModels = [ordered]@{
    moonshine = 'Moonshine/download.moonshine.ai/model/medium-streaming-en/quantized_26_11_02'
    nemotron = 'sherpa-onnx-nemotron-speech-streaming-en-0.6b-560ms-int8-2026-04-25'
    qwen = 'sherpa-onnx-qwen3-asr-0.6B-int8-2026-03-25'
}
$inputs = @($Voices | ForEach-Object {
    $candidate = Join-Path $Artifacts "$_.wav"
    if (-not (Test-Path -LiteralPath $candidate -PathType Leaf)) {
        throw "Audio required for this matrix: $candidate"
    }
    $candidate
})
$reference = Join-Path $Artifacts 'reference.txt'
$output = Join-Path $Artifacts 'results'
$failed = @()
foreach ($model in $orderedModels.Keys) {
    $weights = Join-Path $ModelRoot $orderedModels[$model]
    & $Python -u experiments/asr_long_benchmark/run.py $model --weights $weights --reference $reference --output $output @inputs
    if ($LASTEXITCODE -ne 0) {
        Write-Warning "$model exited with $LASTEXITCODE"
        $failed += $model
    }
}
if ($failed.Count -gt 0) {
    throw "Models with an incomplete matrix: $($failed -join ', ')"
}
& $Python experiments/asr_long_benchmark/summarize.py $output
if ($LASTEXITCODE -ne 0) {
    throw 'Could not aggregate the comparable matrix'
}
