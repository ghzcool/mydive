param(
    [string]$Version = "",
    [string]$ApkPath = "",
    [string]$Destination = "G:\My Drive\Applications"
)

$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot

if (-not $Version) {
    $gradle = Join-Path $root "android\app\build.gradle"
    if (-not (Test-Path -LiteralPath $gradle)) {
        throw "android/app/build.gradle not found; pass -Version"
    }
    $match = [regex]::Match((Get-Content -LiteralPath $gradle -Raw), 'versionName\s+"([^"]+)"')
    if (-not $match.Success) {
        throw "versionName not found in android/app/build.gradle; pass -Version"
    }
    $Version = $match.Groups[1].Value
}

if (-not $ApkPath) {
    $ApkPath = Join-Path $root "dist\companion\MyDiveCompanion-$Version.apk"
}
if (-not (Test-Path -LiteralPath $ApkPath)) {
    throw "APK not found: $ApkPath"
}

$driveRoot = Split-Path -Qualifier $Destination
if (-not (Test-Path -LiteralPath "${driveRoot}\")) {
    throw "Drive $driveRoot is not available for Google Drive copy: $Destination"
}
New-Item -ItemType Directory -Path $Destination -Force | Out-Null

$fileName = Split-Path -Leaf $ApkPath
$target = Join-Path $Destination $fileName
Copy-Item -LiteralPath $ApkPath -Destination $target -Force

$sourceHash = (Get-FileHash -LiteralPath $ApkPath -Algorithm SHA256).Hash
$targetHash = (Get-FileHash -LiteralPath $target -Algorithm SHA256).Hash
if ($sourceHash -ne $targetHash) {
    throw "Hash mismatch after copy: $sourceHash != $targetHash"
}
Write-Output "Copied $fileName to $Destination ($((Get-Item -LiteralPath $target).Length) bytes, SHA-256 $targetHash)"
