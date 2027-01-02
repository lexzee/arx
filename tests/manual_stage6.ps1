[CmdletBinding()]
param(
    [string]$Mount = "V:",
    [switch]$KeepArtifacts
)

$ErrorActionPreference = "Stop"

# Reuse the tested Stage 3C Win32 helper without executing its test sections.
# It provides Open/Create/ReadAll/WriteAll and the POSIX RenameInfoEx API.
$helperSource = [System.IO.File]::ReadAllText(
    (Join-Path $PSScriptRoot "manual_stage3c.ps1")
)
$marker = "Add-Type -TypeDefinition @'"
$start = $helperSource.IndexOf($marker)
if ($start -lt 0) {
    throw "Could not locate the Stage 3C Win32 helper."
}
$start += $marker.Length
$end = $helperSource.IndexOf("'@", $start)
if ($end -lt 0) {
    throw "Could not locate the end of the Stage 3C Win32 helper."
}
Add-Type -TypeDefinition $helperSource.Substring($start, $end - $start)

function Write-TestFile {
    param([string]$Path, [string]$Text)
    $handle = [ArxWin32]::Create($Path)
    try {
        [ArxWin32]::WriteAll($handle, $Text)
    }
    finally {
        $handle.Dispose()
    }
}

function Read-TestFile {
    param([string]$Path)
    $handle = [ArxWin32]::Open($Path, $false)
    try {
        return [ArxWin32]::ReadAll($handle)
    }
    finally {
        $handle.Dispose()
    }
}

function Assert-Equal {
    param($Actual, $Expected, [string]$Message)
    if ($Actual -cne $Expected) {
        throw ("{0}: expected '{1}', got '{2}'" -f $Message, $Expected, $Actual)
    }
}

$mountRoot = $Mount
if (-not $mountRoot.EndsWith('\')) {
    $mountRoot += '\'
}
$testRoot = Join-Path $mountRoot ("__stage6_" + [System.Guid]::NewGuid().ToString("N"))
$source = Join-Path $testRoot "source"
$target = Join-Path $testRoot "target"
$sourceFile = Join-Path $source "keep.txt"
$nestedSource = Join-Path $source "nested"
$nestedSourceFile = Join-Path $nestedSource "move.txt"
$oldFile = Join-Path $target "old.txt"
$nestedTarget = Join-Path $target "nested"
$nestedOldFile = Join-Path $nestedTarget "old.txt"
$sourceHandle = $null
$oldFileHandle = $null
$oldTargetHandle = $null
$succeeded = $false

try {
    [System.IO.Directory]::CreateDirectory($nestedSource) | Out-Null
    [System.IO.Directory]::CreateDirectory($nestedTarget) | Out-Null
    Write-TestFile $sourceFile "source"
    Write-TestFile $nestedSourceFile "nested source"
    Write-TestFile $oldFile "old"
    Write-TestFile $nestedOldFile "old nested"

    # Without FILE_RENAME_REPLACE_IF_EXISTS, the non-empty destination must
    # remain untouched.  The exact Win32 error is driver-dependent.
    $sourceHandle = [ArxWin32]::Open($source, $true)
    $rejected = $false
    try {
        [ArxWin32]::Rename($sourceHandle, $target, $false)
    }
    catch {
        $rejected = $true
    }
    if (-not $rejected) {
        throw "A non-replacing rename unexpectedly replaced the destination."
    }
    Assert-Equal (Read-TestFile $sourceFile) "source" "Source survived no-replace attempt"
    Assert-Equal (Read-TestFile $oldFile) "old" "Destination survived no-replace attempt"

    # Keep old handles open across an explicit atomic subtree replacement.
    $oldFileHandle = [ArxWin32]::Open($oldFile, $false)
    $oldTargetHandle = [ArxWin32]::Open($target, $true)
    [ArxWin32]::Rename($sourceHandle, $target, $true)

    Assert-Equal (Read-TestFile (Join-Path $target "keep.txt")) "source" "Replacement root contents"
    Assert-Equal (Read-TestFile (Join-Path $target "nested\move.txt")) "nested source" "Replacement nested contents"
    Assert-Equal ([ArxWin32]::ReadAll($oldFileHandle)) "old" "Old file handle retains displaced contents"
    if (Test-Path -LiteralPath $oldFile) {
        throw "The displaced pathname still exists after replacement."
    }

    $succeeded = $true
    Write-Host "Stage 6 replacement and old-handle checks passed."
}
finally {
    if ($oldFileHandle) { $oldFileHandle.Dispose() }
    if ($oldTargetHandle) { $oldTargetHandle.Dispose() }
    if ($sourceHandle) { $sourceHandle.Dispose() }

    if ($succeeded -and -not $KeepArtifacts) {
        Remove-Item -LiteralPath $testRoot -Recurse -Force -ErrorAction SilentlyContinue
    }
    else {
        Write-Host "Stage 6 test files retained under: $testRoot"
    }
}

if ($succeeded) {
    Write-Host "`nAll Stage 6 manual checks passed."
}
