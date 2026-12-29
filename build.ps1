param(
    [int]$Keep = 0,
    [string]$Python = ""
)

$ErrorActionPreference = "Stop"
Push-Location $PSScriptRoot
try {
    if (-not $Python) {
        $Python = Join-Path $PSScriptRoot ".venv312/Scripts/python.exe"
    }
    $stage = Join-Path ([IO.Path]::GetTempPath()) ("ledger-build-" + [guid]::NewGuid())
    New-Item -ItemType Directory -Path $stage | Out-Null
    & $Python -m PyInstaller --noconfirm --onedir --windowed --name "个人账本" --distpath "$stage/dist" --workpath "$stage/work" --specpath $stage --exclude-module pandas --exclude-module numpy --exclude-module matplotlib --exclude-module PIL --exclude-module PySide6.QtWebEngineCore --exclude-module PySide6.QtWebEngineWidgets main.py
    if ($LASTEXITCODE) { throw "PyInstaller build failed" }
    $releaseRoot = Join-Path $PSScriptRoot "output"
    New-Item -ItemType Directory -Force -Path $releaseRoot | Out-Null
    $dest = Join-Path $releaseRoot ("个人账本-" + (Get-Date -Format "yyyyMMdd-HHmmss"))
    Move-Item -LiteralPath "$stage/dist/个人账本" -Destination $dest
    foreach ($dll in "icuuc.dll", "icudt78.dll") {
        $path = Join-Path $dest "_internal/$dll"
        if (Test-Path -LiteralPath $path) { Remove-Item -LiteralPath $path }
    }
    $license = Join-Path $PSScriptRoot "LICENSE"
    if (Test-Path -LiteralPath $license) {
        Copy-Item -LiteralPath $license -Destination (Join-Path $dest "LICENSE")
    }
    if ($Keep -gt 0) {
        $builds = Get-ChildItem -LiteralPath $releaseRoot -Directory -Filter "个人账本-*" | Sort-Object Name
        if ($builds.Count -gt $Keep) {
            $builds | Select-Object -First ($builds.Count - $Keep) | Remove-Item -Recurse -Force
        }
    }
    Write-Host "干净发布目录：$dest"
} finally {
    if ($stage -and (Test-Path -LiteralPath $stage)) {
        Remove-Item -LiteralPath $stage -Recurse -Force -ErrorAction SilentlyContinue
    }
    Pop-Location
}
