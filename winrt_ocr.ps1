$ErrorActionPreference = 'Stop'
[Console]::InputEncoding = [Text.UTF8Encoding]::new($false)
[Console]::OutputEncoding = [Text.UTF8Encoding]::new($false)
Add-Type -AssemblyName System.Runtime.WindowsRuntime
$null = [Windows.Graphics.Imaging.BitmapDecoder, Windows.Graphics.Imaging, ContentType=WindowsRuntime]
$null = [Windows.Graphics.Imaging.SoftwareBitmap, Windows.Graphics.Imaging, ContentType=WindowsRuntime]
$null = [Windows.Media.Ocr.OcrEngine, Windows.Foundation, ContentType=WindowsRuntime]
$null = [Windows.Globalization.Language, Windows.Globalization, ContentType=WindowsRuntime]
$method = [System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object {
    $_.Name -eq 'AsTask' -and $_.IsGenericMethod -and $_.GetParameters().Count -eq 1 -and
    $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncOperation`1'
} | Select-Object -First 1
$methods = @{}
function Await-Result($operation, [Type]$type) {
    if (!$methods.ContainsKey($type)) { $methods[$type] = $method.MakeGenericMethod($type) }
    $task = $methods[$type].Invoke($null, @($operation))
    return $task.GetAwaiter().GetResult()
}
$engine = [Windows.Media.Ocr.OcrEngine]::TryCreateFromLanguage([Windows.Globalization.Language]::new('zh-Hans-CN'))
if (!$engine) { throw 'WinRT zh-Hans-CN OCR unavailable' }
[Console]::WriteLine('{"ready":true}')
while ($null -ne ($line = [Console]::ReadLine())) {
    try {
        $req = ConvertFrom-Json -InputObject $line
        $texts = foreach ($encoded in $req.images) {
            $memory = $null
            $stream = $null
            $bitmap = $null
            try {
                $memory = [System.IO.MemoryStream]::new([Convert]::FromBase64String($encoded))
                $stream = [System.IO.WindowsRuntimeStreamExtensions]::AsRandomAccessStream($memory)
                $decoder = Await-Result ([Windows.Graphics.Imaging.BitmapDecoder]::CreateAsync($stream)) ([Windows.Graphics.Imaging.BitmapDecoder])
                $bitmap = Await-Result ($decoder.GetSoftwareBitmapAsync()) ([Windows.Graphics.Imaging.SoftwareBitmap])
                $result = Await-Result ($engine.RecognizeAsync($bitmap)) ([Windows.Media.Ocr.OcrResult])
                # Preserve reading order and line breaks for the matcher and diagnostics.
                [string](($result.Lines | ForEach-Object { $_.Text }) -join "`n")
            } finally {
                if ($bitmap) { $bitmap.Dispose() }
                if ($stream) { $stream.Dispose() }
                if ($memory) { $memory.Dispose() }
            }
        }
        $reply = @{texts = @($texts)}
    } catch {
        $reply = @{error = $_.Exception.Message}
    }
    [Console]::WriteLine((ConvertTo-Json -InputObject $reply -Compress))
}
