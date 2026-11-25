param([Parameter(Mandatory=$true)][string]$InputPath, [string]$Language = 'en')
$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = [Text.UTF8Encoding]::new()
Add-Type -AssemblyName System.Runtime.WindowsRuntime
$null = [Windows.Graphics.Imaging.BitmapDecoder, Windows.Graphics.Imaging, ContentType=WindowsRuntime]
$null = [Windows.Media.Ocr.OcrEngine, Windows.Foundation, ContentType=WindowsRuntime]
$null = [Windows.Globalization.Language, Windows.Globalization, ContentType=WindowsRuntime]
$asTask = [System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object {
    $_.Name -eq 'AsTask' -and $_.IsGenericMethod -and $_.GetGenericArguments().Count -eq 1 -and
    $_.GetParameters().Count -eq 1 -and $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncOperation`1'
} | Select-Object -First 1
function Await-Ocr($Operation, [Type]$ResultType) {
    $task = $asTask.MakeGenericMethod($ResultType).Invoke($null, @($Operation))
    $task.Wait()
    return $task.Result
}
$recognizerLanguage = [Windows.Media.Ocr.OcrEngine]::AvailableRecognizerLanguages | Where-Object {
    $_.LanguageTag -eq $Language -or $_.LanguageTag.StartsWith($Language + '-', [StringComparison]::OrdinalIgnoreCase)
} | Select-Object -First 1
if (-not $recognizerLanguage) { throw ('Windows OCR language is not available: ' + $Language) }
$engine = [Windows.Media.Ocr.OcrEngine]::TryCreateFromLanguage($recognizerLanguage)
if (-not $engine) { throw 'Cannot create Windows OCR engine' }
$fileStream = [IO.File]::OpenRead([IO.Path]::GetFullPath($InputPath))
$stream = [System.IO.WindowsRuntimeStreamExtensions]::AsRandomAccessStream($fileStream)
$decoder = Await-Ocr ([Windows.Graphics.Imaging.BitmapDecoder]::CreateAsync($stream)) ([Windows.Graphics.Imaging.BitmapDecoder])
$bitmap = Await-Ocr ($decoder.GetSoftwareBitmapAsync([Windows.Graphics.Imaging.BitmapPixelFormat]::Bgra8, [Windows.Graphics.Imaging.BitmapAlphaMode]::Premultiplied)) ([Windows.Graphics.Imaging.SoftwareBitmap])
if ($bitmap.PixelWidth -gt [Windows.Media.Ocr.OcrEngine]::MaxImageDimension -or $bitmap.PixelHeight -gt [Windows.Media.Ocr.OcrEngine]::MaxImageDimension) {
    throw 'Image exceeds Windows OCR maximum dimensions'
}
$result = Await-Ocr ($engine.RecognizeAsync($bitmap)) ([Windows.Media.Ocr.OcrResult])
$lines = @(foreach ($line in $result.Lines) {
    if (-not $line.Words.Count) { continue }
    $left = [double]::PositiveInfinity; $top = [double]::PositiveInfinity
    $right = 0.0; $bottom = 0.0
    foreach ($word in $line.Words) {
        $r = $word.BoundingRect
        $left = [Math]::Min($left, $r.X); $top = [Math]::Min($top, $r.Y)
        $right = [Math]::Max($right, $r.X + $r.Width); $bottom = [Math]::Max($bottom, $r.Y + $r.Height)
    }
    [pscustomobject]@{text=$line.Text; bbox=@($left,$top,$right,$bottom)}
})
[pscustomobject]@{width=$bitmap.PixelWidth; height=$bitmap.PixelHeight; language=$recognizerLanguage.LanguageTag; lines=$lines} | ConvertTo-Json -Depth 6 -Compress
