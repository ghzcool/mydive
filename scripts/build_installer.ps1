param(
    [string]$Version = "",
    [string]$IsccPath = ""
)

$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot
Set-Location $root

if (-not $Version) {
    $Version = "0.1.0"
    $pyproject = Join-Path $root "pyproject.toml"
    if (Test-Path $pyproject) {
        $line = Select-String -Path $pyproject -Pattern '^version\s*=\s*"([^"]+)"' | Select-Object -First 1
        if ($line -and $line.Matches.Count -gt 0) { $Version = $line.Matches[0].Groups[1].Value }
    }
}

if (-not (Test-Path "models\vosk-model-small-ru-0.22")) {
    Write-Host "Wake-word model is missing; downloading..."
    & uv run python -m mydive download-models wake
    if ($LASTEXITCODE -ne 0) { throw "Failed to download the wake-word model" }
}
if ((-not (Test-Path "models\piper\ru_RU-irina-medium.onnx")) -or (-not (Test-Path "models\piper\ru_RU-dmitri-medium.onnx"))) {
    Write-Host "Fast Piper voices are missing; downloading..."
    & uv run python -c "from pathlib import Path; from piper.download_voices import download_voice; d=Path('models/piper'); d.mkdir(parents=True, exist_ok=True); download_voice('ru_RU-irina-medium', d); download_voice('ru_RU-dmitri-medium', d)"
    if ($LASTEXITCODE -ne 0) { throw "Failed to download Piper voices" }
}

$runtimeStage = Join-Path $root "packaging\sdcpp"
$runtimeFiles = @("sd-cli.exe", "sd-server.exe", "stable-diffusion.dll", "cublas64_12.dll", "cublasLt64_12.dll", "cudart64_12.dll")
$missingRuntime = @($runtimeFiles | Where-Object { -not (Test-Path -LiteralPath (Join-Path $runtimeStage $_)) })
if ($missingRuntime.Count -gt 0) {
    $runtimeCandidates = @(
        $env:MYDIVE_SDCPP_DIR,
        (Join-Path (Split-Path $root -Parent) "z-image-cpp\sdcpp"),
        (Join-Path $root "z-image-cpp\sdcpp")
    ) | Where-Object { $_ -and (Test-Path -LiteralPath (Join-Path $_ "sd-cli.exe")) }
    if (-not $runtimeCandidates -or @($runtimeCandidates).Count -eq 0) {
        throw "stable-diffusion.cpp runtime not found. Set MYDIVE_SDCPP_DIR to a folder containing sd-cli.exe, sd-server.exe, stable-diffusion.dll and the CUDA/cuBLAS DLLs (or place them in packaging\sdcpp)."
    }
    $runtimeSrc = @($runtimeCandidates)[0]
    Write-Host "Staging stable-diffusion.cpp runtime from $runtimeSrc ..."
    New-Item -ItemType Directory -Path $runtimeStage -Force | Out-Null
    foreach ($file in $runtimeFiles) {
        $srcFile = Join-Path $runtimeSrc $file
        if (-not (Test-Path -LiteralPath $srcFile)) { throw "Missing $file in stable-diffusion.cpp runtime: $runtimeSrc" }
        Copy-Item -LiteralPath $srcFile -Destination (Join-Path $runtimeStage $file) -Force
    }
    foreach ($extra in @("ggml.txt", "stable-diffusion.cpp.txt")) {
        $extraFile = Join-Path $runtimeSrc $extra
        if (Test-Path -LiteralPath $extraFile) {
            Copy-Item -LiteralPath $extraFile -Destination (Join-Path $runtimeStage $extra) -Force
        }
    }
}

Write-Host "Building dependency packs for resources-v1 (playwright/vosk/onnxruntime/ctranslate2/piper_tts)..."
& uv run python scripts\build_dependency_packs.py
if ($LASTEXITCODE -ne 0) { throw "Failed to build dependency packs" }

if (-not (Test-Path "assets\mydive.ico")) {
    & uv run python scripts\make_icon.py
    if ($LASTEXITCODE -ne 0) { throw "Failed to generate the icon" }
}

Write-Host "Building PyInstaller bundle (onedir, windowed)..."
& uv run pyinstaller --noconfirm --clean packaging\mydive.spec
if ($LASTEXITCODE -ne 0) { throw "PyInstaller failed with exit code $LASTEXITCODE" }
if (-not (Test-Path "dist\MyDive\MyDive.exe")) { throw "dist\MyDive\MyDive.exe was not produced" }

Write-Host "Copying bundled stable-diffusion.cpp runtime into dist\MyDive\_internal\sdcpp ..."
$distSdcpp = Join-Path $root "dist\MyDive\_internal\sdcpp"
New-Item -ItemType Directory -Path $distSdcpp -Force | Out-Null
foreach ($file in $runtimeFiles) {
    Copy-Item -LiteralPath (Join-Path $runtimeStage $file) -Destination (Join-Path $distSdcpp $file) -Force
}
foreach ($extra in @("ggml.txt", "stable-diffusion.cpp.txt")) {
    $extraFile = Join-Path $runtimeStage $extra
    if (Test-Path -LiteralPath $extraFile) {
        Copy-Item -LiteralPath $extraFile -Destination (Join-Path $distSdcpp $extra) -Force
    }
}

$candidates = @(
    @(
        $IsccPath,
        "${env:ProgramFiles(x86)}\Inno Setup 6\ISCC.exe",
        "${env:ProgramFiles}\Inno Setup 6\ISCC.exe",
        "${env:LOCALAPPDATA}\Programs\Inno Setup 6\ISCC.exe"
    ) | Where-Object { $_ -and (Test-Path $_) }
)
if ($candidates.Count -eq 0) {
    throw "ISCC.exe not found. Install Inno Setup 6 or pass -IsccPath <path to ISCC.exe>."
}
$iscc = $candidates[0]

Write-Host "Compiling installer with Inno Setup: $iscc"
& $iscc "installer\mydive.iss" "/DMyAppVersion=$Version"
if ($LASTEXITCODE -ne 0) { throw "Inno Setup failed with exit code $LASTEXITCODE" }

$setup = Get-ChildItem "dist\installer" -Filter "MyDiveSetup-*.exe" | Sort-Object LastWriteTime -Descending | Select-Object -First 1
if (-not $setup) { throw "Installer output not found in dist\installer" }
Write-Host "Installer ready: $($setup.FullName) ($([math]::Round($setup.Length / 1MB, 1)) MB)"
