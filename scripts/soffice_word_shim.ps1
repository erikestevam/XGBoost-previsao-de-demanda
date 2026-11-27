param([Parameter(ValueFromRemainingArguments = $true)][string[]]$RemainingArgs)

$outDir = $null
$inputPath = $null
for ($i = 0; $i -lt $RemainingArgs.Count; $i++) {
    if ($RemainingArgs[$i] -eq '--outdir' -and $i + 1 -lt $RemainingArgs.Count) {
        $outDir = $RemainingArgs[$i + 1]
        $i++
        continue
    }
    if (Test-Path -LiteralPath $RemainingArgs[$i] -PathType Leaf) {
        $inputPath = $RemainingArgs[$i]
    }
}

if (-not $outDir -or -not $inputPath) {
    Write-Error 'soffice shim: argumentos --outdir e arquivo de entrada são obrigatórios.'
    exit 2
}

$resolvedInput = (Resolve-Path -LiteralPath $inputPath).Path
$resolvedOut = [System.IO.Path]::GetFullPath($outDir)
[System.IO.Directory]::CreateDirectory($resolvedOut) | Out-Null
$stem = [System.IO.Path]::GetFileNameWithoutExtension($resolvedInput)
$extension = [System.IO.Path]::GetExtension($resolvedInput).ToLowerInvariant()

if ($RemainingArgs -contains 'odt') {
    Write-Error 'soffice shim: conversão intermediária para ODT não implementada.'
    exit 3
}

$outputPdf = Join-Path $resolvedOut ($stem + '.pdf')
$preflightPdf = $env:CODEX_DOCX_PREFLIGHT_PDF
if ($preflightPdf -and (Test-Path -LiteralPath $preflightPdf -PathType Leaf)) {
    Copy-Item -LiteralPath $preflightPdf -Destination $outputPdf -Force
    Write-Output "copy preflight pdf: $outputPdf"
    exit 0
}

$word = $null
$document = $null
try {
    Write-Output 'soffice shim: iniciando Word'
    $word = New-Object -ComObject Word.Application
    $word.Visible = $false
    $word.DisplayAlerts = 0
    $word.AutomationSecurity = 3
    Write-Output 'soffice shim: abrindo documento'
    $document = $word.Documents.Open($resolvedInput, $false, $true)
    Write-Output 'soffice shim: exportando PDF'
    $document.SaveAs2($outputPdf, 17)
    Write-Output "convert $extension -> pdf: $outputPdf"
}
finally {
    if ($document) { $document.Close($false) }
    if ($word) { $word.Quit() }
    if ($document) { [void][System.Runtime.InteropServices.Marshal]::ReleaseComObject($document) }
    if ($word) { [void][System.Runtime.InteropServices.Marshal]::ReleaseComObject($word) }
    [GC]::Collect()
    [GC]::WaitForPendingFinalizers()
}
