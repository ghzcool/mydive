param(
    [Parameter(Mandatory=$true)][string]$DataDir,
    [Parameter(Mandatory=$true)][string]$ManifestUrl,
    [string]$Log = "",
    [string]$Skip = "0"
)

$ErrorActionPreference = "Stop"
$ProgressPreference = "SilentlyContinue"
function Write-Log([string]$Message) {
    try {
        if ($Log) {
            $dir = Split-Path -Parent $Log
            if ($dir -and -not (Test-Path -LiteralPath $dir)) { New-Item -ItemType Directory -Path $dir -Force | Out-Null }
            Add-Content -LiteralPath $Log -Value ("{0} {1}" -f (Get-Date -Format "yyyy-MM-dd HH:mm:ss"), $Message) -Encoding UTF8
        }
    } catch { }
}
try {
    if ($Skip -eq "1") {
        Write-Log "resource download skipped by request"
        exit 0
    }
    try { [Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12 } catch { }
    New-Item -ItemType Directory -Path $DataDir -Force | Out-Null
    Write-Log "resource install started (manifest=$ManifestUrl, data=$DataDir)"
    $manifestPath = Join-Path $env:TEMP ("mydive-resources-" + [guid]::NewGuid().ToString("N").Substring(0, 8) + ".json")
    Invoke-WebRequest -Uri $ManifestUrl -OutFile $manifestPath -UseBasicParsing -Headers @{ "Cache-Control" = "no-cache"; "User-Agent" = "mydive-installer-resources/1.0" }
    $manifest = Get-Content -LiteralPath $manifestPath -Raw -Encoding UTF8 | ConvertFrom-Json
    Remove-Item -LiteralPath $manifestPath -Force -ErrorAction SilentlyContinue
    $baseUrl = [string]$manifest.base_url
    if (-not $baseUrl) { $baseUrl = ($ManifestUrl -replace "/resources-manifest\.json$", "") }
    $baseUrl = $baseUrl.TrimEnd("/")
    $downloaded = 0
    $skipped = 0
    $downloadedBytes = 0
    foreach ($item in @($manifest.files)) {
        $rel = ([string]$item.path).Replace("\", "/").TrimStart("/")
        if ($rel -match "(^|/)\.\.(/|$)") { throw "unsafe resource path: $rel" }
        $asset = [string]$item.asset
        if (-not $asset) { $asset = $rel.Replace("/", "__") }
        $target = Join-Path $DataDir ($rel.Replace("/", "\"))
        $parent = Split-Path -Parent $target
        if ($parent -and -not (Test-Path -LiteralPath $parent)) { New-Item -ItemType Directory -Path $parent -Force | Out-Null }
        $expectedSize = [int64]$item.size
        $expectedHash = ([string]$item.sha256).ToLowerInvariant()
        $ok = $false
        if (Test-Path -LiteralPath $target) {
            try {
                $f = Get-Item -LiteralPath $target
                if (($expectedSize -le 0) -or ($f.Length -eq $expectedSize)) {
                    $actual = (Get-FileHash -LiteralPath $target -Algorithm SHA256).Hash.ToLowerInvariant()
                    if ($actual -eq $expectedHash) { $ok = $true }
                }
            } catch { $ok = $false }
        }
        if ($ok) { $skipped++; continue }
        $url = "$baseUrl/$([uri]::EscapeDataString($asset))"
        $tmp = "$target.part"
        Write-Log "downloading $rel ($expectedSize bytes)"
        try {
            Invoke-WebRequest -Uri $url -OutFile $tmp -UseBasicParsing -Headers @{ "User-Agent" = "mydive-installer-resources/1.0" }
            $actual = (Get-FileHash -LiteralPath $tmp -Algorithm SHA256).Hash.ToLowerInvariant()
            if ($expectedHash -and ($actual -ne $expectedHash)) { throw "sha256 mismatch for $rel" }
            Move-Item -LiteralPath $tmp -Destination $target -Force
            $downloaded++
            $downloadedBytes += (Get-Item -LiteralPath $target).Length
        } finally {
            if (Test-Path -LiteralPath $tmp) { Remove-Item -LiteralPath $tmp -Force -ErrorAction SilentlyContinue }
        }
    }
    # ImageMagick portable is downloaded directly from the manufacturer (official
    # GitHub release), verified by SHA-256 and extracted into the user data dir
    # without running an installer or touching the system PATH.
    $imUrl = "https://github.com/ImageMagick/ImageMagick/releases/download/7.1.2-38/ImageMagick-7.1.2-38-portable-Q16-x64.7z"
    $imSha256 = "19fa9c5a02bbcb3f980f47b27d2fc3170dc94839dcd412661526676fd92b37a7"
    $imDir = Join-Path $DataDir "imagemagick"
    $imExe = Join-Path $imDir "magick.exe"
    if (Test-Path -LiteralPath $imExe) {
        Write-Log "ImageMagick portable already present at $imExe"
    } else {
        Write-Log "downloading ImageMagick portable from manufacturer: $imUrl"
        $imArchive = Join-Path $env:TEMP ("mydive-imagemagick-" + [guid]::NewGuid().ToString("N").Substring(0, 8) + ".7z")
        $imExtract = Join-Path $env:TEMP ("mydive-imagemagick-" + [guid]::NewGuid().ToString("N").Substring(0, 8))
        try {
            Invoke-WebRequest -Uri $imUrl -OutFile $imArchive -UseBasicParsing -Headers @{ "User-Agent" = "mydive-installer-imagemagick/1.0" }
            $actualImSha = (Get-FileHash -LiteralPath $imArchive -Algorithm SHA256).Hash.ToLowerInvariant()
            if ($actualImSha -ne $imSha256) { throw "sha256 mismatch for ImageMagick portable: $actualImSha" }
            New-Item -ItemType Directory -Path $imExtract -Force | Out-Null
            & tar.exe -xf $imArchive -C $imExtract
            if ($LASTEXITCODE -ne 0) { throw "tar.exe failed to extract ImageMagick portable (exit $LASTEXITCODE)" }
            $imMagick = Get-ChildItem -LiteralPath $imExtract -Recurse -Filter "magick.exe" -File | Select-Object -First 1
            if (-not $imMagick) { throw "magick.exe not found after extracting ImageMagick portable" }
            $imRoot = Split-Path -Parent $imMagick.FullName
            if (Test-Path -LiteralPath $imDir) { Remove-Item -LiteralPath $imDir -Recurse -Force }
            New-Item -ItemType Directory -Path $imDir -Force | Out-Null
            Get-ChildItem -LiteralPath $imRoot -Force | ForEach-Object {
                Move-Item -LiteralPath $_.FullName -Destination (Join-Path $imDir $_.Name) -Force
            }
            if (-not (Test-Path -LiteralPath $imExe)) { throw "ImageMagick magick.exe was not placed in $imDir" }
            Write-Log "ImageMagick portable installed to $imDir"
        } finally {
            if (Test-Path -LiteralPath $imArchive) { Remove-Item -LiteralPath $imArchive -Force -ErrorAction SilentlyContinue }
            if (Test-Path -LiteralPath $imExtract) { Remove-Item -LiteralPath $imExtract -Recurse -Force -ErrorAction SilentlyContinue }
        }
    }
    # FFmpeg portable is downloaded from the upstream FFmpeg Windows build provider
    # (BtbN FFmpeg-Builds on GitHub; linked from ffmpeg.org/download.html), verified
    # by the release asset SHA-256 digest when available, and extracted to the user
    # data folder without installing anything system-wide.
    $ffAssetName = "ffmpeg-n8.1-latest-win64-gpl-shared-8.1.zip"
    $ffUrl = "https://github.com/FFmpeg-Builds/FFmpeg-Builds/releases/download/latest/$ffAssetName"
    $ffSha256 = ""
    $ffDir = Join-Path $DataDir "ffmpeg"
    $ffExe = Join-Path $ffDir "bin\ffmpeg.exe"
    $ffProbeExe = Join-Path $ffDir "bin\ffprobe.exe"
    if ((Test-Path -LiteralPath $ffExe) -and (Test-Path -LiteralPath $ffProbeExe)) {
        Write-Log "FFmpeg portable already present at $ffExe"
    } else {
        try {
            $ffApi = Invoke-RestMethod -Uri "https://api.github.com/repos/FFmpeg-Builds/FFmpeg-Builds/releases/latest" -UseBasicParsing -Headers @{ "User-Agent" = "mydive-installer-ffmpeg/1.0"; "Accept" = "application/vnd.github+json" }
            $ffReleaseAsset = @($ffApi.assets) | Where-Object { $_.name -eq $ffAssetName } | Select-Object -First 1
            if ($ffReleaseAsset) {
                if ($ffReleaseAsset.browser_download_url) { $ffUrl = [string]$ffReleaseAsset.browser_download_url }
                if ($ffReleaseAsset.digest -and (([string]$ffReleaseAsset.digest) -match '^sha256:([0-9a-fA-F]+)$')) {
                    $ffSha256 = $Matches[1].ToLowerInvariant()
                }
            }
        } catch {
            Write-Log ("FFmpeg release metadata lookup failed, using direct latest URL: " + $_.Exception.Message)
        }
        Write-Log "downloading FFmpeg portable from provider: $ffUrl"
        $ffArchive = Join-Path $env:TEMP ("mydive-ffmpeg-" + [guid]::NewGuid().ToString("N").Substring(0, 8) + ".zip")
        $ffExtract = Join-Path $env:TEMP ("mydive-ffmpeg-" + [guid]::NewGuid().ToString("N").Substring(0, 8))
        try {
            Invoke-WebRequest -Uri $ffUrl -OutFile $ffArchive -UseBasicParsing -Headers @{ "User-Agent" = "mydive-installer-ffmpeg/1.0" }
            if ($ffSha256) {
                $actualFfSha = (Get-FileHash -LiteralPath $ffArchive -Algorithm SHA256).Hash.ToLowerInvariant()
                if ($actualFfSha -ne $ffSha256) { throw "sha256 mismatch for FFmpeg portable: $actualFfSha" }
            }
            New-Item -ItemType Directory -Path $ffExtract -Force | Out-Null
            & tar.exe -xf $ffArchive -C $ffExtract
            if ($LASTEXITCODE -ne 0) { throw "tar.exe failed to extract FFmpeg portable (exit $LASTEXITCODE)" }
            $ffFound = Get-ChildItem -LiteralPath $ffExtract -Recurse -Filter "ffmpeg.exe" -File | Select-Object -First 1
            if (-not $ffFound) { throw "ffmpeg.exe not found after extracting FFmpeg portable" }
            $ffBin = Split-Path -Parent $ffFound.FullName
            $ffPackageRoot = Split-Path -Parent $ffBin
            if (Test-Path -LiteralPath $ffDir) { Remove-Item -LiteralPath $ffDir -Recurse -Force }
            New-Item -ItemType Directory -Path $ffDir -Force | Out-Null
            Get-ChildItem -LiteralPath $ffPackageRoot -Force | ForEach-Object {
                Move-Item -LiteralPath $_.FullName -Destination (Join-Path $ffDir $_.Name) -Force
            }
            if (-not (Test-Path -LiteralPath $ffExe) -or -not (Test-Path -LiteralPath $ffProbeExe)) {
                throw "FFmpeg portable extraction did not produce bin\ffmpeg.exe and bin\ffprobe.exe"
            }
            Write-Log "FFmpeg portable installed to $ffDir"
        } finally {
            if (Test-Path -LiteralPath $ffArchive) { Remove-Item -LiteralPath $ffArchive -Force -ErrorAction SilentlyContinue }
            if (Test-Path -LiteralPath $ffExtract) { Remove-Item -LiteralPath $ffExtract -Recurse -Force -ErrorAction SilentlyContinue }
        }
    }
    $tmpStateDir = Join-Path $DataDir ".mydive"
    if (-not (Test-Path -LiteralPath $tmpStateDir)) { New-Item -ItemType Directory -Path $tmpStateDir -Force | Out-Null }
    $state = @{ version = [string]$manifest.version; updated_at = (Get-Date).ToString("o") } | ConvertTo-Json -Compress
    Set-Content -LiteralPath (Join-Path $tmpStateDir "resources-state.json") -Value $state -Encoding UTF8
    Write-Log ("resource install finished: downloaded={0} skipped={1} bytes={2}" -f $downloaded, $skipped, $downloadedBytes)
    exit 0
} catch {
    Write-Log ("resource install failed: {0}" -f $_.Exception.Message)
    exit 1
}
