[CmdletBinding()]
param(
    [string]$Python = "py",
    [string]$Mount = "V:",
    [switch]$KeepArtifacts
)

$ErrorActionPreference = "Stop"
if ($env:OS -ne "Windows_NT") {
    throw "This harness requires 64-bit Windows with WinFsp 2022 or newer."
}

$repoRoot = Split-Path -Parent $PSScriptRoot
$null = Get-Command $Python -ErrorAction Stop
& $Python -c "import sys; assert sys.version_info >= (3, 11); import PySide6, win32crypt, winfspy; from winfspy.plumbing import lib"
if ($LASTEXITCODE -ne 0) {
    throw "Install Python 3.11+, PySide6, pywin32, and winfspy, then rerun."
}

$helperDir = Join-Path ([System.IO.Path]::GetTempPath()) (
    "arx-handle-helper-" + [System.Guid]::NewGuid().ToString("N")
)
New-Item -ItemType Directory -Force -Path $helperDir | Out-Null
$helperExe = Join-Path $helperDir "ArxHandleHelper.exe"
$helperSource = Get-Content (Join-Path $repoRoot "tests/handle_helper.cs") -Raw
Add-Type -TypeDefinition $helperSource -OutputAssembly $helperExe -OutputType ConsoleApplication

$arguments = @(
    (Join-Path $repoRoot "tests/manual_windows_release.py"),
    "--mount", $Mount,
    "--handle-helper", $helperExe
)
if ($KeepArtifacts) {
    $arguments += "--keep-artifacts"
}

try {
    & $Python @arguments
    if ($LASTEXITCODE -ne 0) {
        throw "Native Windows release integration harness failed."
    }
}
finally {
    if (-not $KeepArtifacts) {
        Remove-Item $helperDir -Recurse -Force -ErrorAction SilentlyContinue
    }
    else {
        Write-Host "Helper artifacts retained at $helperDir"
    }
}
