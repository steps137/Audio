param(
    [Parameter(Mandatory = $true)] [string]$Summary,
    [Parameter(Mandatory = $true)] [string]$Destination
)

# Plot full-length runs only. Each point is the median of the run-level values.
Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName System.Drawing
Add-Type -AssemblyName System.Windows.Forms.DataVisualization

$summaryRows = Get-Content -LiteralPath $Summary -Encoding UTF8 -Raw | ConvertFrom-Json
$rows = $summaryRows |
    Where-Object { $null -eq $_.limit_s -and $_.mode -ne 'archive' -and $null -ne $_.first_p50_s }
if (@($rows).Count -lt 2) {
    throw 'At least two full-length configurations with word timing are required.'
}

$voiceLabels = @{ nastasia = 'Настасья'; ernesto = 'Ernesto' }
$voiceColors = @{ nastasia = [Drawing.Color]::FromArgb(21, 93, 134); ernesto = [Drawing.Color]::FromArgb(160, 63, 18) }
$policyLabels = @{ direct = ''; 'hold-last' = ' −1'; 'confirm-two' = ' ×2' }
$chart = [System.Windows.Forms.DataVisualization.Charting.Chart]::new()
try {
    $chart.Width = 1080
    $chart.Height = 640
    $chart.BackColor = [Drawing.Color]::White
    $area = $chart.ChartAreas.Add('Latency')
    $area.AxisX.Title = 'Медиана задержки первого правильного слова, мс'
    $area.AxisY.Title = 'Правок на 100 итоговых слов'
    $delayValues = $rows | ForEach-Object { 1000 * $_.first_p50_s.median } | Measure-Object -Minimum -Maximum
    $area.AxisX.Minimum = 100 * [Math]::Floor(($delayValues.Minimum - 25) / 100)
    $area.AxisX.Maximum = 100 * [Math]::Ceiling(($delayValues.Maximum + 25) / 100)
    $area.AxisX.Interval = 200
    $area.AxisX.LabelStyle.Format = '0'
    $area.AxisY.IsStartedFromZero = $true
    foreach ($axis in @($area.AxisX, $area.AxisY)) {
        $axis.TitleFont = [Drawing.Font]::new('Arial', 13)
        $axis.LabelStyle.Font = [Drawing.Font]::new('Arial', 11)
        $axis.MajorGrid.LineColor = [Drawing.Color]::Gainsboro
    }
    $title = $chart.Titles.Add('Задержка и количество исправлений')
    $title.Font = [Drawing.Font]::new('Arial', 18, [Drawing.FontStyle]::Bold)
    $legend = $chart.Legends.Add('Voices')
    $legend.Docking = [System.Windows.Forms.DataVisualization.Charting.Docking]::Bottom
    $legend.Font = [Drawing.Font]::new('Arial', 11)
    foreach ($voiceGroup in ($rows | Group-Object -Property voice)) {
        $voice = $voiceGroup.Name
        $series = $chart.Series.Add($voiceLabels[$voice])
        $series.ChartType = [System.Windows.Forms.DataVisualization.Charting.SeriesChartType]::Point
        $series.MarkerStyle = if ($voice -eq 'nastasia') { 'Circle' } else { 'Triangle' }
        $series.MarkerSize = 11
        $series.Color = $voiceColors[$voice]
        $series.Font = [Drawing.Font]::new('Arial', 10)
        foreach ($row in $voiceGroup.Group) {
            $index = $series.Points.AddXY(1000 * $row.first_p50_s.median, $row.edits_per_100.median)
            $series.Points[$index].Label = $row.mode.ToUpperInvariant() + $policyLabels[$row.policy]
        }
    }
    $chart.SaveImage([IO.Path]::GetFullPath($Destination), 'Png')
} finally {
    $chart.Dispose()
}
