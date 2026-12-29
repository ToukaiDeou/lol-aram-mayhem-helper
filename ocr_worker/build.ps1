$ErrorActionPreference = 'Stop'
$Framework = Join-Path $env:SystemRoot 'Microsoft.NET\Framework64\v4.0.30319'
$Metadata = Join-Path $env:SystemRoot 'System32\WinMetadata'
$References = foreach ($Name in 'Foundation','Media','Graphics','Globalization','Storage') {
    "/reference:$Metadata\Windows.$Name.winmd"
}
& "$Framework\csc.exe" /nologo /target:winexe /optimize+ /codepage:65001 /reference:System.Web.Extensions.dll /reference:System.Runtime.dll `
    @References `
    "/out:$PSScriptRoot\..\assets\WinRTOcrWorker.exe" "$PSScriptRoot\WinRTOcrWorker.cs"
if ($LASTEXITCODE -ne 0) { throw 'Failed to build WinRT OCR worker' }
