[CmdletBinding()]
param(
    [string]$Python = "py",
    [switch]$SkipInstaller,
    [switch]$SkipPortable,
    [switch]$KeepArtifacts
)

$ErrorActionPreference = "Stop"

if ($env:OS -ne "Windows_NT") {
    throw "Run this script on 64-bit Windows. Linux cannot build the WinFsp application executables."
}

$repoRoot = Split-Path -Parent $PSScriptRoot
$outputRoot = Join-Path $repoRoot "dist"
$stageDir = Join-Path $outputRoot "windows-x64"
$installerDir = Join-Path $outputRoot "installer"
$buildRoot = Join-Path ([System.IO.Path]::GetTempPath()) (
    "arx-release-" + [System.Guid]::NewGuid().ToString("N")
)
New-Item -ItemType Directory -Force -Path @(
    $outputRoot, $stageDir, $installerDir, $buildRoot
) | Out-Null

$versionMatch = [regex]::Match(
    (Get-Content (Join-Path $repoRoot "pyproject.toml") -Raw),
    '(?m)^version\s*=\s*"([^"]+)"'
)
if (-not $versionMatch.Success) {
    throw "Could not read the project version from pyproject.toml."
}
$version = $versionMatch.Groups[1].Value

$null = Get-Command $Python -ErrorAction Stop
& $Python -c "import sys; raise SystemExit(0 if sys.version_info >= (3, 11) else 1)"
if ($LASTEXITCODE -ne 0) {
    throw "Python 3.11 or newer is required. Pass -Python with a suitable interpreter."
}

# winfspy needs the native WinFsp installation at build and run time.  Do not
# silently produce an executable which cannot mount a vault.
$winFspFound = $false
foreach ($registryPath in @(
    'HKLM:\SOFTWARE\WinFsp',
    'HKLM:\SOFTWARE\WOW6432Node\WinFsp',
    'HKCU:\Software\WinFsp'
)) {
    try {
        $properties = Get-ItemProperty -LiteralPath $registryPath `
            -Name InstallDir -ErrorAction Stop
        if ($properties.InstallDir) {
            $winFspFound = $true
            break
        }
    }
    catch {
        # Try the next registry view.
    }
}
if (-not $winFspFound) {
    throw "Install WinFsp 2022 (1.10) or newer before building the Windows release."
}

$venvDir = Join-Path $buildRoot "venv"
& $Python -m venv $venvDir
if ($LASTEXITCODE -ne 0) {
    throw "Could not create the release virtual environment."
}
$venvPython = Join-Path $venvDir "Scripts\python.exe"
& $venvPython -m pip install --upgrade pip
& $venvPython -m pip install $repoRoot -r (Join-Path $repoRoot "packaging/requirements-windows.txt")
if ($LASTEXITCODE -ne 0) {
    throw "Could not install the project and PyInstaller."
}

# The wheel remains useful for Python-based local installations.
& $venvPython -m pip wheel $repoRoot --no-deps --wheel-dir $outputRoot
if ($LASTEXITCODE -ne 0) {
    throw "The Python wheel build failed."
}

$env:ARX_REPO_ROOT = $repoRoot
$guiWork = Join-Path $buildRoot "pyinstaller-gui"
$cliWork = Join-Path $buildRoot "pyinstaller-cli"
& $venvPython -m PyInstaller --noconfirm --clean `
    --distpath $stageDir --workpath $guiWork `
    (Join-Path $repoRoot "packaging/pyinstaller_gui.spec")
if ($LASTEXITCODE -ne 0 -or -not (Test-Path (Join-Path $stageDir "arx-gui.exe"))) {
    throw "The GUI executable build failed."
}
& $venvPython -m PyInstaller --noconfirm --clean `
    --distpath $stageDir --workpath $cliWork `
    (Join-Path $repoRoot "packaging/pyinstaller_cli.spec")
if ($LASTEXITCODE -ne 0 -or -not (Test-Path (Join-Path $stageDir "arx-cli.exe"))) {
    throw "The CLI executable build failed."
}

Copy-Item (Join-Path $repoRoot "RELEASE_NOTES.md") $stageDir -Force
Copy-Item (Join-Path $repoRoot "packaging/windows/README.txt") `
    (Join-Path $stageDir "README.txt") -Force

$portablePath = Join-Path $outputRoot `
    "arx-$version-windows-x64-portable.zip"
if (-not $SkipPortable) {
    if (Test-Path $portablePath) {
        Remove-Item $portablePath -Force
    }
    Add-Type -AssemblyName System.IO.Compression.FileSystem
    [System.IO.Compression.ZipFile]::CreateFromDirectory($stageDir, $portablePath)
    Write-Host "Portable ZIP: $portablePath"
}

$installerPath = Join-Path $installerDir `
    "arx-$version-windows-x64-setup.exe"
if (-not $SkipInstaller) {
    $isccCommand = Get-Command ISCC.exe -ErrorAction SilentlyContinue
    $isccPath = if ($isccCommand) { $isccCommand.Source } else { $null }
    if (-not $isccPath) {
        foreach ($baseDirectory in @(${env:ProgramFiles(x86)}, $env:ProgramFiles)) {
            if (-not $baseDirectory) {
                continue
            }
            foreach ($candidate in @(
                (Join-Path $baseDirectory "Inno Setup 7\ISCC.exe"),
                (Join-Path $baseDirectory "Inno Setup 6\ISCC.exe")
            )) {
                if (Test-Path $candidate) {
                    $isccPath = $candidate
                    break
                }
            }
            if ($isccPath) {
                break
            }
        }
    }
    if (-not $isccPath -or -not (Test-Path $isccPath)) {
        throw "Inno Setup 7 or 6 was not found. The wheel and portable ZIP were built; install ISCC.exe and rerun for the installer."
    }
    & $isccPath (Join-Path $repoRoot "packaging/windows/arx.iss") `
        "/DMyAppVersion=$version"
    if ($LASTEXITCODE -ne 0 -or -not (Test-Path $installerPath)) {
        throw "The Inno Setup installer build failed."
    }
    Write-Host "Installer: $installerPath"
}

$artifacts = @()
$wheel = Get-ChildItem $outputRoot -Filter "arx-$version-*.whl" |
    Sort-Object LastWriteTime -Descending | Select-Object -First 1
if ($wheel) {
    $artifacts += $wheel.FullName
}
if (-not $SkipPortable -and (Test-Path $portablePath)) {
    $artifacts += $portablePath
}
if (-not $SkipInstaller -and (Test-Path $installerPath)) {
    $artifacts += $installerPath
}
$checksumLines = foreach ($artifact in $artifacts) {
    "{0}  {1}" -f `
        (Get-FileHash $artifact -Algorithm SHA256).Hash.ToLowerInvariant(), `
        [System.IO.Path]::GetFileName($artifact)
}
Set-Content (Join-Path $outputRoot "SHA256SUMS.txt") `
    -Value $checksumLines -Encoding ascii
Write-Host "Checksums: $(Join-Path $outputRoot 'SHA256SUMS.txt')"

if ($KeepArtifacts) {
    Write-Host "Temporary build directory retained: $buildRoot"
}
else {
    Remove-Item $buildRoot -Recurse -Force
}
