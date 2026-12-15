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
