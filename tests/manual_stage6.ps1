[CmdletBinding()]
param(
    [string]$Mount = "V:",
    [string]$VaultObjects = ".\Vault\objects",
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

function Get-ObjectSet {
    $result = @{}
    Get-ChildItem -LiteralPath $VaultObjects -File | ForEach-Object {
        $result[$_.Name] = $_.Length
    }
    return $result
}

function Wait-ForWrittenObject {
    param($Before, [string]$Text)
    # Dispose can return before WinFsp finishes Cleanup/Close.  Wait for the
    # written generation and a stable object snapshot before renaming.
    $byteCount = [System.Text.Encoding]::UTF8.GetByteCount($Text)
    $expectedSize = if ($byteCount -eq 0) { 20 } else { $byteCount + 40 }
    $stableSnapshots = 0
    $previous = $null
    for ($attempt = 0; $attempt -lt 100; $attempt++) {
        $after = Get-ObjectSet
        $newNames = @(
            $after.Keys | Where-Object { -not $Before.ContainsKey($_) }
        )
        $snapshot = @(
            $after.Keys | Sort-Object | ForEach-Object { "$_=$($after[$_])" }
        ) -join ','
        if ($snapshot -ceq $previous) {
            $stableSnapshots++
        }
        else {
            $stableSnapshots = 0
            $previous = $snapshot
        }
        $matchingNames = @(
            $newNames | Where-Object { $after[$_] -eq $expectedSize }
        )
        $emptyGenerations = @(
            $newNames | Where-Object { $after[$_] -eq 20 }
        )
        # The creation handle can retain both the initial empty object and the
        # written object until its final Close.  These fixtures use non-empty
        # text, so wait for the written generation and for the empty generation
        # to be reclaimed rather than requiring exactly one new object name.
        if ($matchingNames.Count -eq 1 -and
            $emptyGenerations.Count -eq 0 -and $stableSnapshots -ge 2) {
            return
        }
        Start-Sleep -Milliseconds 50
    }
    $after = Get-ObjectSet
    $newNames = @(
        $after.Keys | Where-Object { -not $Before.ContainsKey($_) }
    )
    $details = @($newNames | ForEach-Object { "$_=$($after[$_])" }) -join ', '
    throw "Timed out waiting for the written object for '$Text'. Found: $details"
}

function Write-TestFile {
    param([string]$Path, [string]$Text)
    $before = Get-ObjectSet
    $handle = [ArxWin32]::Create($Path)
    try {
        [ArxWin32]::WriteAll($handle, $Text)
    }
    finally {
        $handle.Dispose()
    }
    Wait-ForWrittenObject -Before $before -Text $Text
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
    if ([string]$Actual -cne [string]$Expected) {
        throw ("{0}: expected '{1}', got '{2}'" -f $Message, $Expected, $Actual)
    }
}

function Assert-PathMissing {
    param([string]$Path, [string]$Message)
    $parent = [System.IO.Path]::GetDirectoryName($Path)
    $name = [System.IO.Path]::GetFileName($Path)
    for ($attempt = 0; $attempt -lt 100; $attempt++) {
        $names = @(Get-ChildItem -LiteralPath $parent -Force -Name)
        if ($names -notcontains $name) {
            return
        }
        Start-Sleep -Milliseconds 50
    }
    throw "FAIL: $Message. Path still exists: $Path"
}

$mountRoot = $Mount
if (-not $mountRoot.EndsWith('\')) {
    $mountRoot += '\'
}
if (-not (Test-Path -LiteralPath $VaultObjects -PathType Container)) {
    throw "Encrypted objects directory not found: $VaultObjects"
}
$testRoot = Join-Path $mountRoot ("__stage6_" + [System.Guid]::NewGuid().ToString("N"))

# The collision target is only used for the no-replace check.  The replacement
# target is separate so no pathname reads or handles from that check can remain
# in its subtree before the native directory replacement.
$source = Join-Path $testRoot "source"
$collisionTarget = Join-Path $testRoot "collision-target"
$target = Join-Path $testRoot "target"
$sourceFile = Join-Path $source "keep.txt"
$nestedSource = Join-Path $source "nested"
$nestedSourceFile = Join-Path $nestedSource "move.txt"
$collisionFile = Join-Path $collisionTarget "old.txt"
$nestedTarget = Join-Path $target "nested"
$targetOldFile = Join-Path $target "old.txt"
$nestedTargetOldFile = Join-Path $nestedTarget "old.txt"
$fileSource = Join-Path $testRoot "file-source.txt"
$fileTarget = Join-Path $testRoot "file-target.txt"

$sourceHandle = $null
$replacementSourceHandle = $null
$fileSourceHandle = $null
$oldFileHandle1 = $null
$oldFileHandle2 = $null
$succeeded = $false

try {
    Write-Host "[1/3] Create fixtures and verify no-replace rejection"
    [System.IO.Directory]::CreateDirectory($nestedSource) | Out-Null
    [System.IO.Directory]::CreateDirectory($nestedTarget) | Out-Null
    [System.IO.Directory]::CreateDirectory($collisionTarget) | Out-Null
    Write-TestFile $sourceFile "source"
    Write-TestFile $nestedSourceFile "nested source"
    Write-TestFile $collisionFile "collision old"
    Write-TestFile $targetOldFile "target old"
    Write-TestFile $nestedTargetOldFile "nested target old"
    Write-TestFile $fileSource "new file"
    Write-TestFile $fileTarget "old file"

    $sourceHandle = [ArxWin32]::Open($source, $true)
    $rejected = $false
    try {
        [ArxWin32]::Rename($sourceHandle, $collisionTarget, $false)
    }
    catch {
        $rejected = $true
    }
    if (-not $rejected) {
        throw "A non-replacing rename unexpectedly replaced the destination."
    }
    Assert-Equal (Read-TestFile $sourceFile) "source" "Source survived no-replace attempt"
    Assert-Equal (Read-TestFile $collisionFile) "collision old" "Destination survived no-replace attempt"
    $sourceHandle.Dispose()
    $sourceHandle = $null

    Write-Host "[2/3] Replace a non-empty directory with closed destination children"
    # WinFsp 1.10 rejects replacement of a directory with open child handles
    # before calling ARXOperations.rename.  Keep this native check to the
    # supported closed-child case; callback tests cover displaced subtree
    # handles directly.
    $replacementSourceHandle = [ArxWin32]::Open($source, $true)
    [ArxWin32]::Rename($replacementSourceHandle, $target, $true)
    Assert-Equal (Read-TestFile (Join-Path $target "keep.txt")) "source" "Replacement root contents"
    Assert-Equal (Read-TestFile (Join-Path $target "nested\move.txt")) "nested source" "Replacement nested contents"
    Assert-PathMissing $targetOldFile "Displaced target file pathname removed"
    Assert-PathMissing $nestedTargetOldFile "Displaced nested pathname removed"

    Write-Host "[3/3] Replace a file while destination handles are open"
    # Native POSIX file replacement supports retained destination handles.
    # This complements the callback-level directory-subtree handle tests.
    $fileSourceHandle = [ArxWin32]::Open($fileSource, $false)
    $oldFileHandle1 = [ArxWin32]::Open($fileTarget, $false)
    $oldFileHandle2 = [ArxWin32]::Open($fileTarget, $false)
    [ArxWin32]::Rename($fileSourceHandle, $fileTarget, $true)
    Assert-Equal ([ArxWin32]::ReadAll($oldFileHandle1)) "old file" "First old file handle retains contents"
    Assert-Equal ([ArxWin32]::ReadAll($oldFileHandle2)) "old file" "Second old file handle retains contents"
    Assert-Equal ([ArxWin32]::ReadAll($fileSourceHandle)) "new file" "Source handle follows replacement"
    Assert-Equal (Read-TestFile $fileTarget) "new file" "Replacement pathname contains source contents"

    $succeeded = $true
    Write-Host "Stage 6 native replacement checks passed."
}
finally {
    if ($oldFileHandle1) { $oldFileHandle1.Dispose() }
    if ($oldFileHandle2) { $oldFileHandle2.Dispose() }
    if ($fileSourceHandle) { $fileSourceHandle.Dispose() }
    if ($replacementSourceHandle) { $replacementSourceHandle.Dispose() }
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
    Write-Host "Directory-subtree displaced handles are covered by tests/test_filesystem_handles.py; WinFsp may reject native directory replacement with open child handles before the ARX callback."
}
