@echo off
rem Downloads the installer named in the release.json next to this file, checks its SHA-256, then opens it.
setlocal DisableDelayedExpansion
chcp 65001 >nul
rem The path goes through the environment so that no character in it is read as code.
set "AIHUB_SETUP=%~f0"
powershell -NoProfile -ExecutionPolicy Bypass -Command "$s = [IO.File]::ReadAllText($env:AIHUB_SETUP); & ([scriptblock]::Create($s.Substring($s.IndexOf('#POWER' + 'SHELL'))))"
set "rc=%errorlevel%"
if not "%rc%"=="0" pause >nul
exit /b %rc%

#POWERSHELL (cmd never reads below the exit line)
$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = New-Object Text.UTF8Encoding $false
$dir = $null

function Stop-Setup($message) {
    if ($dir) { Remove-Item -LiteralPath $dir -Recurse -Force -ErrorAction SilentlyContinue }
    Write-Host $message
    Write-Host 'Chưa chạy gì trên máy này. Nhấn phím bất kỳ để đóng cửa sổ.'
    exit 1
}

try {
    $json = Join-Path (Split-Path -LiteralPath $env:AIHUB_SETUP) 'release.json'
    $release = [IO.File]::ReadAllText($json) | ConvertFrom-Json
    $url = [string]$release.windows.url
    $sha = [string]$release.windows.sha256
} catch {
    Stop-Setup "Không đọc được release.json cạnh setup.bat. Hãy giải nén cả file ZIP rồi chạy lại."
}
if (-not $url -or -not $sha) { Stop-Setup 'Chưa có bản phát hành cho Windows.' }

$uri = $url -as [Uri]
$https = $uri.Scheme -eq 'https' -or ($uri.Scheme -eq 'http' -and $uri.Host -eq '127.0.0.1')
if (-not $https) { Stop-Setup "Địa chỉ tải trong release.json không phải https: $url" }

try {
    $dir = Join-Path ([IO.Path]::GetTempPath()) ('ai-hub-' + [Guid]::NewGuid().ToString('N'))
    [void][IO.Directory]::CreateDirectory($dir)
    $file = Join-Path $dir ([IO.Path]::GetFileName($uri.LocalPath))
    Write-Host "Đang tải AI Hub $($release.version), xin chờ..."
    [Net.ServicePointManager]::SecurityProtocol = [Net.ServicePointManager]::SecurityProtocol -bor 'Tls12'
    (New-Object Net.WebClient).DownloadFile($uri, $file)
    $stream = [IO.File]::OpenRead($file)
    $got = [BitConverter]::ToString([Security.Cryptography.SHA256]::Create().ComputeHash($stream)) -replace '-'
    $stream.Close()
} catch {
    Stop-Setup "Không tải được bộ cài. Kiểm tra mạng rồi thử lại.`n$($_.Exception.Message)"
}
if ($got -ne $sha) { Stop-Setup 'Sai mã SHA-256: file tải về không đúng bản phát hành, đã xoá.' }

try {
    Start-Process -FilePath $file -WorkingDirectory $dir
} catch {
    Stop-Setup "Không mở được bộ cài.`n$($_.Exception.Message)"
}
Write-Host 'Đã mở bộ cài AI Hub.'
