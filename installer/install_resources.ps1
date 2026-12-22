param(
    [Parameter(Mandatory=$true)][string]$DataDir,
    [Parameter(Mandatory=$true)][string]$ManifestUrl,
    [string]$Log = "",
    [string]$Skip = "0",
    [string]$ProgressPath = ""
)

$ErrorActionPreference = "Stop"
$ProgressPreference = "SilentlyContinue"
$script:DownloadedBytes = [int64]0
$script:TotalBytes = [int64]0
$script:DonePath = if ($ProgressPath) { "$ProgressPath.done" } else { "" }

function Write-Log([string]$Message) {
    try {
        if ($Log) {
            $dir = Split-Path -Parent $Log
            if ($dir -and -not (Test-Path -LiteralPath $dir)) { New-Item -ItemType Directory -Path $dir -Force | Out-Null }
            $file = Get-Item -LiteralPath $Log -ErrorAction SilentlyContinue
            if ($file -and $file.Length -gt 65536) {
                $tail = @(Get-Content -LiteralPath $Log -Tail 500 -ErrorAction SilentlyContinue)
                Set-Content -LiteralPath $Log -Value $tail -Encoding UTF8 -ErrorAction SilentlyContinue
            }
            Add-Content -LiteralPath $Log -Value ("{0} {1}" -f (Get-Date -Format "yyyy-MM-dd HH:mm:ss"), $Message) -Encoding UTF8
        }
    } catch { }
}

function Write-InstallProgress {
    param(
        [int]$Percent = -1,
        [string]$Label = "",
        [int]$Done = 0,
        [string]$ErrorText = ""
    )
    if (-not $ProgressPath) { return }
    $safeLabel = ([string]$Label -replace '[^\x20-\x7E]', '?')
    $safeError = (([string]$ErrorText -replace '[\r\n]+', ' ') -replace '[^\x20-\x7E]', '?')
    $downMb = [int64][Math]::Floor($script:DownloadedBytes / 1MB)
    $totalMb = [int64][Math]::Floor([Math]::Max($script:TotalBytes, $script:DownloadedBytes) / 1MB)
    $text = "{0}`n{1}`n{2}`n{3}`n{4}`n{5}`n" -f $Percent, $downMb, $totalMb, $safeLabel, $Done, $safeError
    $dir = Split-Path -Parent $ProgressPath
    if ($dir -and -not (Test-Path -LiteralPath $dir)) { New-Item -ItemType Directory -Path $dir -Force | Out-Null }
    # Write directly with retries: a rename/delete can race with the installer reading the file.
    for ($attempt = 0; $attempt -lt 100; $attempt++) {
        try {
            [System.IO.File]::WriteAllText($ProgressPath, $text, [System.Text.Encoding]::ASCII)
            return
        } catch {
            Start-Sleep -Milliseconds 30
        }
    }
}

function Write-DoneMarker {
    param([int]$Failed = 0, [string]$ErrorText = "")
    if (-not $script:DonePath) { return }
    $safeError = (([string]$ErrorText -replace '[\r\n]+', ' ') -replace '[^\x20-\x7E]', '?')
    $text = if ($Failed) { "1|$safeError" } else { "0" }
    for ($attempt = 0; $attempt -lt 100; $attempt++) {
        try {
            [System.IO.File]::WriteAllText($script:DonePath, $text, [System.Text.Encoding]::ASCII)
            return
        } catch {
            Start-Sleep -Milliseconds 30
        }
    }
}

function Download-UrlToFile {
    param(
        [Parameter(Mandatory=$true)][string]$Url,
        [Parameter(Mandatory=$true)][string]$OutFile,
        [string]$Label = "",
        [bool]$AddToTotal = $true
    )
    $script:ProgressLabel = $Label
    Write-InstallProgress -Percent -1 -Label ("connecting: " + $Label)
    $request = [System.Net.HttpWebRequest]::Create($Url)
    $request.UserAgent = "mydive-installer-resources/1.0"
    $request.Timeout = 60000
    $request.ReadWriteTimeout = 300000
    $response = $null
    $stream = $null
    $out = $null
    try {
        $response = $request.GetResponse()
        $length = [int64]$response.ContentLength
        if ($AddToTotal -and $length -gt 0) { $script:TotalBytes += $length }
        $stream = $response.GetResponseStream()
        $out = [System.IO.File]::Open($OutFile, [System.IO.FileMode]::Create, [System.IO.FileAccess]::Write, [System.IO.FileShare]::None)
        $buffer = New-Object byte[] 262144
        $last = [DateTime]::UtcNow
        while ($true) {
            $read = $stream.Read($buffer, 0, $buffer.Length)
            if ($read -le 0) { break }
            $out.Write($buffer, 0, $read)
            $script:DownloadedBytes += $read
            $now = [DateTime]::UtcNow
            if (($now - $last).TotalMilliseconds -ge 180) {
                if ($script:TotalBytes -gt 0) {
                    $pct = [int][Math]::Min(99, [Math]::Floor($script:DownloadedBytes * 100.0 / $script:TotalBytes))
                } else {
                    $pct = -1
                }
                Write-InstallProgress -Percent $pct -Label $Label
                $last = $now
            }
        }
        $out.Flush()
    } finally {
        if ($out -ne $null) { try { $out.Close() } catch { } }
        if ($stream -ne $null) { try { $stream.Close() } catch { } }
        if ($response -ne $null) { try { $response.Close() } catch { } }
    }
    if ($script:TotalBytes -gt 0) {
        $pct = [int][Math]::Min(99, [Math]::Floor($script:DownloadedBytes * 100.0 / $script:TotalBytes))
    } else {
        $pct = 100
    }
    Write-InstallProgress -Percent $pct -Label $Label
}

function Download-WithRetry {
    param(
        [Parameter(Mandatory=$true)][string]$Url,
        [Parameter(Mandatory=$true)][string]$OutFile,
        [string]$Label = "",
        [bool]$AddToTotal = $true,
        [int]$Attempts = 3
    )
    for ($attempt = 1; $attempt -le $Attempts; $attempt++) {
        try {
            Download-UrlToFile -Url $Url -OutFile $OutFile -Label $Label -AddToTotal:$AddToTotal
            return
        } catch {
            if (Test-Path -LiteralPath $OutFile) {
                Remove-Item -LiteralPath $OutFile -Force -ErrorAction SilentlyContinue
            }
            if ($attempt -ge $Attempts) { throw }
            Write-Log ("download retry {0}/{1} for {2}: {3}" -f $attempt, $Attempts, $Label, $_.Exception.Message)
            Start-Sleep -Seconds 2
        }
    }
}

function Add-EstimatedRemoteSize {
    param([string]$Url)
    try {
        $request = [System.Net.HttpWebRequest]::Create($Url)
        $request.Method = "HEAD"
        $request.UserAgent = "mydive-installer-resources/1.0"
        $request.Timeout = 15000
        $response = $request.GetResponse()
        try {
            $length = [int64]$response.ContentLength
            if ($length -gt 0) { $script:TotalBytes += $length }
        } finally {
            try { $response.Close() } catch { }
        }
    } catch { }
}

try {
    if ($Skip -eq "1") {
        Write-Log "resource download skipped by request"
        Write-InstallProgress -Percent 100 -Label "skipped" -Done 1
        Write-DoneMarker -Failed 0
        exit 0
    }
    try { [Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12 } catch { }
    New-Item -ItemType Directory -Path $DataDir -Force | Out-Null
    Write-Log "resource install started (manifest=$ManifestUrl, data=$DataDir)"
    $script:InstallErrors = @()
    $script:Manifest = $null
    try {
    Write-InstallProgress -Percent -1 -Label "manifest"
    $manifestPath = Join-Path $env:TEMP ("mydive-resources-" + [guid]::NewGuid().ToString("N").Substring(0, 8) + ".json")
    Invoke-WebRequest -Uri $ManifestUrl -OutFile $manifestPath -UseBasicParsing -Headers @{ "Cache-Control" = "no-cache"; "User-Agent" = "mydive-installer-resources/1.0" }
    $manifest = Get-Content -LiteralPath $manifestPath -Raw -Encoding UTF8 | ConvertFrom-Json
    $script:Manifest = $manifest
    Remove-Item -LiteralPath $manifestPath -Force -ErrorAction SilentlyContinue
    $baseUrl = [string]$manifest.base_url
    if (-not $baseUrl) { $baseUrl = ($ManifestUrl -replace "/resources-manifest\.json$", "") }
    $baseUrl = $baseUrl.TrimEnd("/")
    $downloaded = 0
    $skipped = 0
    $downloadedBytes = 0
    $plan = @()
    $plannedBytes = [int64]0
    Write-InstallProgress -Percent -1 -Label "checking resources"
    foreach ($item in @($manifest.files)) {
        $rel = ([string]$item.path).Replace("\", "/").TrimStart("/")
        if ($rel -match "(^|/)\.\.(/|$)") { throw "unsafe resource path: $rel" }
        # The stable-diffusion.cpp runtime is bundled in the app distribution.
        if (($rel -eq "sdcpp") -or $rel.StartsWith("sdcpp/")) { $skipped++; continue }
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
        $plan += [pscustomobject]@{ Rel = $rel; Asset = $asset; Target = $target; ExpectedSize = $expectedSize; ExpectedHash = $expectedHash }
        if ($expectedSize -gt 0) { $plannedBytes += $expectedSize }
    }
    $script:TotalBytes = $plannedBytes
    $script:DownloadedBytes = [int64]0
    $script:ProgressLabel = "resources"
    Write-InstallProgress -Percent 0 -Label "downloading resources"
    foreach ($entry in $plan) {
        $rel = $entry.Rel
        $target = $entry.Target
        $expectedSize = $entry.ExpectedSize
        $expectedHash = $entry.ExpectedHash
        $url = "$baseUrl/$([uri]::EscapeDataString($entry.Asset))"
        $tmp = "$target.part"
        Write-Log "downloading $rel ($expectedSize bytes)"
        Write-InstallProgress -Percent ([int][Math]::Min(99, [Math]::Floor($script:DownloadedBytes * 100.0 / [Math]::Max([int64]1, $script:TotalBytes)))) -Label $rel
        try {
            Download-WithRetry -Url $url -OutFile $tmp -Label $rel -AddToTotal:$false
            Write-InstallProgress -Percent -1 -Label ("verifying " + $rel)
            $actual = (Get-FileHash -LiteralPath $tmp -Algorithm SHA256).Hash.ToLowerInvariant()
            if ($expectedHash -and ($actual -ne $expectedHash)) { throw "sha256 mismatch for $rel" }
            Move-Item -LiteralPath $tmp -Destination $target -Force
            $downloaded++
            $downloadedBytes += (Get-Item -LiteralPath $target).Length
        } finally {
            if (Test-Path -LiteralPath $tmp) { Remove-Item -LiteralPath $tmp -Force -ErrorAction SilentlyContinue }
        }
    }
    } catch {
        $msg = "manifest resources: " + $_.Exception.Message
        $script:InstallErrors += $msg
        Write-Log $msg
    }
    # ImageMagick portable is downloaded directly from the manufacturer (official
    # GitHub release), verified by SHA-256 and extracted into the user data dir
    # without running an installer or touching the system PATH.  This phase is
    # independent from the manifest phase so a resource-v1 failure does not leave
    # the ImageMagick/FFmpeg tools uninstalled.
    $imUrl = "https://github.com/ImageMagick/ImageMagick/releases/download/7.1.2-38/ImageMagick-7.1.2-38-portable-Q16-x64.7z"
    $imSha256 = "19fa9c5a02bbcb3f980f47b27d2fc3170dc94839dcd412661526676fd92b37a7"
    $imDir = Join-Path $DataDir "imagemagick"
    $imExe = Join-Path $imDir "magick.exe"
    try {
    if ((Test-Path -LiteralPath $imExe) -and ((Get-Item -LiteralPath $imExe).Length -gt 0)) {
        Write-Log "ImageMagick portable already present at $imExe"
    } else {
        Write-Log "downloading ImageMagick portable from manufacturer: $imUrl"
        $imArchive = Join-Path $env:TEMP ("mydive-imagemagick-" + [guid]::NewGuid().ToString("N").Substring(0, 8) + ".7z")
        $imExtract = Join-Path $env:TEMP ("mydive-imagemagick-" + [guid]::NewGuid().ToString("N").Substring(0, 8))
        try {
            Download-WithRetry -Url $imUrl -OutFile $imArchive -Label "ImageMagick portable" -AddToTotal:$true
            Write-InstallProgress -Percent -1 -Label "verifying ImageMagick portable"
            $actualImSha = (Get-FileHash -LiteralPath $imArchive -Algorithm SHA256).Hash.ToLowerInvariant()
            if ($actualImSha -ne $imSha256) { throw "sha256 mismatch for ImageMagick portable: $actualImSha" }
            Write-InstallProgress -Percent -1 -Label "extracting ImageMagick portable"
            New-Item -ItemType Directory -Path $imExtract -Force | Out-Null
            $sevenZip = Join-Path $env:TEMP ("mydive-7zr-" + [guid]::NewGuid().ToString("N").Substring(0, 8) + ".exe")
            $sevenZipUrl = "https://www.7-zip.org/a/7zr.exe"
            $sevenZipSha = "256feca8e274e5da655e2a284fabafd9f554365eb164862089dacd4e8276d282"
            $imExtractErrors = @()
            try {
                $imExtracted = $false
                try {
                    Download-WithRetry -Url $sevenZipUrl -OutFile $sevenZip -Label "7-Zip extractor" -AddToTotal:$false
                    $actualSevenZip = (Get-FileHash -LiteralPath $sevenZip -Algorithm SHA256).Hash.ToLowerInvariant()
                    if ($actualSevenZip -ne $sevenZipSha) { throw "sha256 mismatch for 7zr.exe: $actualSevenZip" }
                    & $sevenZip x $imArchive ("-o" + $imExtract) -y | Out-Null
                    if ($LASTEXITCODE -ne 0) { throw "7zr.exe failed to extract ImageMagick portable (exit $LASTEXITCODE)" }
                    $imExtracted = $true
                } catch {
                    $imExtractErrors += ("7zr: " + $_.Exception.Message)
                    Write-Log ("ImageMagick 7zr extraction failed, trying System32 tar.exe: " + $_.Exception.Message)
                }
                if (-not $imExtracted) {
                    if (Test-Path -LiteralPath $imExtract) { Remove-Item -LiteralPath $imExtract -Recurse -Force -ErrorAction SilentlyContinue }
                    New-Item -ItemType Directory -Path $imExtract -Force | Out-Null
                    $sysTar = Join-Path $env:SystemRoot "System32\tar.exe"
                    if (-not (Test-Path -LiteralPath $sysTar)) { throw ("System32 tar.exe not found; " + ($imExtractErrors -join "; ")) }
                    & $sysTar -xf $imArchive -C $imExtract
                    if ($LASTEXITCODE -ne 0) { throw ("System32 tar.exe failed to extract ImageMagick portable (exit $LASTEXITCODE); " + ($imExtractErrors -join "; ")) }
                    $imExtracted = $true
                }
            } finally {
                if (Test-Path -LiteralPath $sevenZip) { Remove-Item -LiteralPath $sevenZip -Force -ErrorAction SilentlyContinue }
            }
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
    } catch {
        $msg = "ImageMagick portable: " + $_.Exception.Message
        $script:InstallErrors += $msg
        Write-Log $msg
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
    try {
    if ((Test-Path -LiteralPath $ffExe) -and (Test-Path -LiteralPath $ffProbeExe) -and ((Get-Item -LiteralPath $ffExe).Length -gt 0) -and ((Get-Item -LiteralPath $ffProbeExe).Length -gt 0)) {
        Write-Log "FFmpeg portable already present at $ffExe"
    } else {
        try {
            Write-InstallProgress -Percent -1 -Label "FFmpeg metadata"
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
            Download-WithRetry -Url $ffUrl -OutFile $ffArchive -Label "FFmpeg portable" -AddToTotal:$true
            Write-InstallProgress -Percent -1 -Label "verifying FFmpeg portable"
            if ($ffSha256) {
                $actualFfSha = (Get-FileHash -LiteralPath $ffArchive -Algorithm SHA256).Hash.ToLowerInvariant()
                if ($actualFfSha -ne $ffSha256) { throw "sha256 mismatch for FFmpeg portable: $actualFfSha" }
            }
            Write-InstallProgress -Percent -1 -Label "extracting FFmpeg portable"
            New-Item -ItemType Directory -Path $ffExtract -Force | Out-Null
            Expand-Archive -LiteralPath $ffArchive -DestinationPath $ffExtract -Force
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
    } catch {
        $msg = "FFmpeg portable: " + $_.Exception.Message
        $script:InstallErrors += $msg
        Write-Log $msg
    }
    $tmpStateDir = Join-Path $DataDir ".mydive"
    if (-not (Test-Path -LiteralPath $tmpStateDir)) { New-Item -ItemType Directory -Path $tmpStateDir -Force | Out-Null }
    $manifestForState = $script:Manifest
    $stateVersion = if ($manifestForState) { [string]$manifestForState.version } else { "" }
    $state = @{ version = $stateVersion; updated_at = (Get-Date).ToString("o"); errors = @($script:InstallErrors) } | ConvertTo-Json -Compress
    Set-Content -LiteralPath (Join-Path $tmpStateDir "resources-state.json") -Value $state -Encoding UTF8
    if ($script:InstallErrors.Count -gt 0) { throw ($script:InstallErrors -join "; ") }
    Write-Log ("resource install finished: downloaded={0} skipped={1} bytes={2}" -f $downloaded, $skipped, $downloadedBytes)
    Write-InstallProgress -Percent 100 -Label "done" -Done 1 -ErrorText ""
    Write-DoneMarker -Failed 0
    exit 0
} catch {
    Write-Log ("resource install failed: {0}" -f $_.Exception.Message)
    Write-InstallProgress -Percent -1 -Label "failed" -Done 1 -ErrorText ("resource install failed: " + $_.Exception.Message)
    Write-DoneMarker -Failed 1 -ErrorText ("resource install failed: " + $_.Exception.Message)
    exit 1
}
