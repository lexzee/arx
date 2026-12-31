[CmdletBinding()]
param(
    [string]$Mount = "V:",
    [string]$VaultObjects = ".\Vault\objects"
)

$ErrorActionPreference = "Stop"

Write-Host ("Stage 3C environment: PowerShell {0}; 64-bit process: {1}" -f
    $PSVersionTable.PSVersion, [Environment]::Is64BitProcess)
$winFspBinDirs = @()
if ($env:WINFSP_DEBUG_PATH) {
    $winFspBinDirs += $env:WINFSP_DEBUG_PATH
}
if ($env:WINFSP_LIBRARY_PATH) {
    $winFspBinDirs += Join-Path $env:WINFSP_LIBRARY_PATH "bin"
}
$winFspInstallDir = $null
foreach ($registryPath in @(
    'HKLM:\SOFTWARE\WinFsp',
    'HKLM:\SOFTWARE\WOW6432Node\WinFsp'
)) {
    try {
        $winFspInstallDir = (Get-ItemProperty -LiteralPath $registryPath `
            -Name InstallDir -ErrorAction Stop).InstallDir
        if ($winFspInstallDir) { break }
    }
    catch {
        # Try the other registry view.
    }
}
if ($winFspInstallDir) {
    $winFspBinDirs += Join-Path $winFspInstallDir "bin"
}
$programFilesX86 = [Environment]::GetEnvironmentVariable("ProgramFiles(x86)")
foreach ($programFiles in @($env:ProgramFiles, $programFilesX86)) {
    if ($programFiles) {
        $winFspBinDirs += Join-Path $programFiles "WinFsp\bin"
    }
}
$winFspDllName = if ([Environment]::Is64BitProcess) {
    "winfsp-x64.dll"
} else {
    "winfsp-x86.dll"
}
$winFspDll = $winFspBinDirs | ForEach-Object {
    Join-Path $_ $winFspDllName
} | Where-Object { Test-Path -LiteralPath $_ -PathType Leaf } |
    Select-Object -First 1
if (-not $winFspDll) {
    $winFspDll = $winFspBinDirs | ForEach-Object {
        Join-Path $_ "winfsp.dll"
    } | Where-Object { Test-Path -LiteralPath $_ -PathType Leaf } |
        Select-Object -First 1
}
if ($winFspDll) {
    $winFspVersion = [System.Diagnostics.FileVersionInfo]::GetVersionInfo($winFspDll)
    Write-Host ("WinFsp file: {0}; file version: {1}; product version: {2}" -f
        $winFspDll, $winFspVersion.FileVersion, $winFspVersion.ProductVersion)
} else {
    Write-Host "WinFsp file: not found; check WINFSP_DEBUG_PATH and WINFSP_LIBRARY_PATH"
}
try {
    $checkoutHead = & git -C (Split-Path -Parent $PSScriptRoot) rev-parse HEAD
    if ($LASTEXITCODE -eq 0) {
        Write-Host "Harness checkout HEAD: $checkoutHead"
    }
}
catch {
    Write-Host "Harness checkout HEAD unavailable: $($_.Exception.Message)"
}

# WinFsp 2022+ and Windows 10 1607+ are required for POSIX unlink/rename.
# The helper opens handles with FILE_SHARE_DELETE and uses the extended
# handle-based APIs; MoveFile/File.Delete use legacy semantics instead.
Add-Type -TypeDefinition @'
using System;
using System.ComponentModel;
using System.IO;
using System.Runtime.InteropServices;
using System.Text;
using Microsoft.Win32.SafeHandles;

public static class ArxWin32
{
    // DELETE is bit 16; 0x00100000 is SYNCHRONIZE, not DELETE.
    private const uint DeleteAccess = 0x00010000;
    private const uint FileReadAttributes = 0x00000080;
    private const uint GenericRead = 0x80000000;
    private const uint GenericWrite = 0x40000000;
    private const uint ShareAll = 0x00000007;
    private const uint OpenExisting = 3;
    private const uint CreateAlways = 2;
    private const uint FileFlagBackupSemantics = 0x02000000;
    private const uint FileAttributeNormal = 0x00000080;
    private const uint FileBegin = 0;
    // Win32 FILE_INFO_BY_HANDLE_CLASS values (not the NT values 65/64).
    private const int FileRenameInfoEx = 22;
    private const int FileDispositionInfoEx = 21;
    private const uint RenameReplaceIfExists = 0x00000001;
    private const uint RenamePosixSemantics = 0x00000002;
    private const uint DispositionDelete = 0x00000001;
    private const uint DispositionPosixSemantics = 0x00000002;

    [StructLayout(LayoutKind.Sequential)]
    private struct RenameInfoEx
    {
        public uint Flags;
        // RootDirectory alignment supplies any architecture-specific padding.
        public IntPtr RootDirectory;
        public uint FileNameLength;
        public ushort FileName;
    }

    [DllImport("kernel32.dll", CharSet = CharSet.Unicode, SetLastError = true)]
    private static extern IntPtr CreateFile(
        string fileName,
        uint desiredAccess,
        uint shareMode,
        IntPtr securityAttributes,
        uint creationDisposition,
        uint flagsAndAttributes,
        IntPtr templateFile);

    [DllImport("kernel32.dll", SetLastError = true)]
    private static extern bool SetFileInformationByHandle(
        SafeFileHandle fileHandle,
        int fileInformationClass,
        IntPtr fileInformation,
        uint bufferLength);

    [DllImport("kernel32.dll", SetLastError = true)]
    private static extern bool SetFilePointerEx(
        SafeFileHandle fileHandle,
        long distanceToMove,
        IntPtr newFilePointer,
        uint moveMethod);

    [DllImport("kernel32.dll", SetLastError = true)]
    private static extern bool SetEndOfFile(SafeFileHandle fileHandle);

    [DllImport("kernel32.dll", SetLastError = true)]
    private static extern bool ReadFile(
        SafeFileHandle fileHandle,
        [Out] byte[] buffer,
        uint bytesToRead,
        out uint bytesRead,
        IntPtr overlapped);

    [DllImport("kernel32.dll", SetLastError = true)]
    private static extern bool WriteFile(
        SafeFileHandle fileHandle,
        [In] byte[] buffer,
        uint bytesToWrite,
        out uint bytesWritten,
        IntPtr overlapped);

    [DllImport("kernel32.dll", SetLastError = true)]
    private static extern bool FlushFileBuffers(SafeFileHandle fileHandle);

    [DllImport("kernel32.dll", EntryPoint = "GetVolumeInformationByHandleW", SetLastError = true)]
    private static extern bool GetVolumeInformationByHandleW(
        SafeFileHandle fileHandle,
        IntPtr volumeNameBuffer,
        uint volumeNameSize,
        IntPtr volumeSerialNumber,
        IntPtr maximumComponentLength,
        out uint fileSystemFlags,
        IntPtr fileSystemNameBuffer,
        uint fileSystemNameSize);

    private static Win32Exception Error(string operation, string path)
    {
        int error = Marshal.GetLastWin32Error();
        return new Win32Exception(
            error,
            operation + " failed for " + path + " (Win32 error " + error + ")");
    }

    public static SafeFileHandle Open(string path, bool directory)
    {
        // Directories must not be opened with write access.  The rename
        // operation only needs DELETE and FILE_READ_ATTRIBUTES on them.
        uint access = DeleteAccess | (directory
            ? FileReadAttributes
            : GenericRead | GenericWrite);
        uint flags = directory ? FileFlagBackupSemantics : FileAttributeNormal;
        IntPtr handle = CreateFile(
            path, access, ShareAll, IntPtr.Zero, OpenExisting, flags,
            IntPtr.Zero);
        if (handle == new IntPtr(-1))
            throw Error("CreateFile", path);
        return new SafeFileHandle(handle, true);
    }

    public static SafeFileHandle Create(string path)
    {
        IntPtr handle = CreateFile(
            path, GenericRead | GenericWrite | DeleteAccess, ShareAll,
            IntPtr.Zero, CreateAlways, FileAttributeNormal, IntPtr.Zero);
        if (handle == new IntPtr(-1))
            throw Error("CreateFile(CreateAlways)", path);
        return new SafeFileHandle(handle, true);
    }

    public static uint GetFileSystemFlags(SafeFileHandle handle)
    {
        uint flags;
        if (!GetVolumeInformationByHandleW(
            handle, IntPtr.Zero, 0, IntPtr.Zero, IntPtr.Zero,
            out flags, IntPtr.Zero, 0))
            throw Error("GetVolumeInformationByHandle", "handle");
        return flags;
    }

    public static string ReadAll(SafeFileHandle handle)
    {
        if (!SetFilePointerEx(handle, 0, IntPtr.Zero, FileBegin))
            throw Error("SetFilePointerEx", "handle");

        using (var output = new MemoryStream())
        {
            byte[] buffer = new byte[4096];
            while (true)
            {
                uint count;
                if (!ReadFile(handle, buffer, (uint)buffer.Length,
                    out count, IntPtr.Zero))
                    throw Error("ReadFile", "handle");
                if (count == 0)
                    break;
                output.Write(buffer, 0, (int)count);
            }
            return Encoding.UTF8.GetString(output.ToArray());
        }
    }

    public static void WriteAll(SafeFileHandle handle, string text)
    {
        byte[] bytes = Encoding.UTF8.GetBytes(text);
        if (!SetFilePointerEx(handle, 0, IntPtr.Zero, FileBegin) ||
            !SetEndOfFile(handle))
            throw Error("SetEndOfFile", "handle");

        if (bytes.Length > 0)
        {
            uint written;
            if (!WriteFile(handle, bytes, (uint)bytes.Length,
                out written, IntPtr.Zero))
                throw Error("WriteFile", "handle");
            if (written != (uint)bytes.Length)
                throw new IOException("WriteFile wrote a partial buffer");
        }
        if (!FlushFileBuffers(handle))
            throw Error("FlushFileBuffers", "handle");
    }

    public static void Rename(
        SafeFileHandle handle, string newPath, bool replaceIfExists)
    {
        byte[] name = Encoding.Unicode.GetBytes(newPath + "\0");
        int nameOffset = Marshal.OffsetOf(
            typeof(RenameInfoEx), "FileName").ToInt32();
        // FILE_RENAME_INFO contains FileName[1] and may have trailing
        // alignment.  Use the full declared size plus the complete name so
        // both Win32 and native NT buffer-size checks are satisfied.
        int allocationSize = Marshal.SizeOf(typeof(RenameInfoEx)) + name.Length;
        int bufferLength = allocationSize;
        IntPtr buffer = Marshal.AllocHGlobal(allocationSize);
        try
        {
            for (int index = 0; index < allocationSize; index++)
                Marshal.WriteByte(buffer, index, 0);

            RenameInfoEx info = new RenameInfoEx();
            info.Flags = RenamePosixSemantics |
                (replaceIfExists ? RenameReplaceIfExists : 0);
            info.RootDirectory = IntPtr.Zero;
            info.FileNameLength = (uint)(name.Length - 2);
            Marshal.StructureToPtr(info, buffer, false);
            Marshal.Copy(name, 0, IntPtr.Add(buffer, nameOffset), name.Length);

            if (!SetFileInformationByHandle(
                handle, FileRenameInfoEx, buffer, (uint)bufferLength))
                throw Error("SetFileInformationByHandle(RenameEx)", newPath);
        }
        finally
        {
            Marshal.FreeHGlobal(buffer);
        }
    }

    public static void Delete(SafeFileHandle handle)
    {
        IntPtr buffer = Marshal.AllocHGlobal(4);
        try
        {
            Marshal.WriteInt32(buffer,
                (int)(DispositionDelete | DispositionPosixSemantics));
            if (!SetFileInformationByHandle(
                handle, FileDispositionInfoEx, buffer, 4))
                throw Error("SetFileInformationByHandle(DispositionEx)", "handle");
        }
        finally
        {
            Marshal.FreeHGlobal(buffer);
        }
    }
}
'@

$mountRoot = $Mount
if (-not $mountRoot.EndsWith('\')) {
    $mountRoot += '\'
}

if (-not (Test-Path -LiteralPath $VaultObjects -PathType Container)) {
    throw "Encrypted objects directory not found: $VaultObjects"
}

$guid = [System.Guid]::NewGuid()
$testRoot = Join-Path $mountRoot ("__stage3c_" + $guid.ToString("N"))
$script:ArxRunId = $guid.ToString("N")
$script:ArxPid = [System.Diagnostics.Process]::GetCurrentProcess().Id

function Write-ArxTrace {
    param([string]$Message)
    Write-Host ("ARX-HARNESS: run={0} pid={1} {2}" -f
        $script:ArxRunId, $script:ArxPid, $Message)
}

function Get-ArxHandleToken {
    param($Handle)
    if ($null -eq $Handle) {
        return "null"
    }
    return ("0x{0:X16}" -f $Handle.DangerousGetHandle().ToInt64())
}

Write-ArxTrace "harness-start testRoot=$testRoot"

function Assert-Equal {
    param($Actual, $Expected, [string]$Message)
    Write-ArxTrace "assert-begin message=$Message"
    if ([string]$Actual -cne [string]$Expected) {
        Write-ArxTrace "assert-fail message=$Message actual=$Actual expected=$Expected"
        throw "FAIL: $Message. Expected '$Expected', got '$Actual'."
    }
    Write-ArxTrace "assert-pass message=$Message"
    Write-Host "PASS: $Message"
}

function Assert-PathMissing {
    param([string]$Path, [string]$Message)
    Write-ArxTrace "assert-begin message=$Message path=$Path"
    $parent = [System.IO.Path]::GetDirectoryName($Path)
    $name = [System.IO.Path]::GetFileName($Path)
    # File.Exists can hide access errors.  Enumerate the parent so a
    # delete-pending pathname is not mistaken for a missing pathname.
    # Closing the disposition handle can complete Cleanup asynchronously.
    for ($attempt = 0; $attempt -lt 100; $attempt++) {
        $names = @(Get-ChildItem -LiteralPath $parent -Force -Name)
        if ($names -notcontains $name) {
            Write-ArxTrace "assert-pass message=$Message path=$Path"
            Write-Host "PASS: $Message"
            return
        }
        Start-Sleep -Milliseconds 50
    }
    Write-ArxTrace "assert-fail message=$Message path=$Path"
    throw "FAIL: $Message. Path still exists: $Path"
}

function Get-ObjectSet {
    $result = @{}
    Get-ChildItem -LiteralPath $VaultObjects -File | ForEach-Object {
        $result[$_.Name] = $_.Length
    }
    return $result
}

function Get-NewObjectName {
    param($Before, [string]$Message, [string]$Text)
    Write-ArxTrace "assert-begin message=$Message text=$Text"
    # Handle creation and WinFsp Cleanup/Close can overlap.  The initial empty
    # object and the first written generation may both exist during that window.
    # These tests use small, single-chunk UTF-8 strings;
    # encrypt_bytes emits 20 bytes for empty input and plaintext length + 40
    # bytes for a nonempty object.  Wait for the written generation, not merely
    # the first snapshot containing one new name.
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
        } else {
            $stableSnapshots = 0
            $previous = $snapshot
        }
        if ($newNames.Count -eq 1 -and
            $after[$newNames[0]] -eq $expectedSize -and
            $stableSnapshots -ge 2) {
            Write-ArxTrace "assert-pass message=$Message object=$($newNames[0])"
            return $newNames[0]
        }
        Start-Sleep -Milliseconds 50
    }
    $after = Get-ObjectSet
    $newNames = @(
        $after.Keys | Where-Object { -not $Before.ContainsKey($_) }
    )
    $details = @($newNames | ForEach-Object { "$_=$($after[$_])" }) -join ', '
    Write-ArxTrace "assert-fail message=$Message details=$details"
    throw "FAIL: $Message. Expected one written object of size $expectedSize after close, found: $details"
}

function Assert-ObjectPresent {
    param([string]$ObjectName, [string]$Message)
    Write-ArxTrace "assert-begin message=$Message object=$ObjectName"
    $after = Get-ObjectSet
    if (-not $after.ContainsKey($ObjectName)) {
        Write-ArxTrace "assert-fail message=$Message object=$ObjectName"
        throw "FAIL: $Message. Object is missing: $ObjectName"
    }
    Write-ArxTrace "assert-pass message=$Message object=$ObjectName"
    Write-Host "PASS: $Message"
}

function Assert-ObjectRemoved {
    param([string]$ObjectName, [string]$Message)
    Write-ArxTrace "assert-begin message=$Message object=$ObjectName"
    # WinFsp can complete the final Close after Dispose returns.
    for ($attempt = 0; $attempt -lt 100; $attempt++) {
        $after = Get-ObjectSet
        if (-not $after.ContainsKey($ObjectName)) {
            Write-ArxTrace "assert-pass message=$Message object=$ObjectName"
            Write-Host "PASS: $Message"
            return
        }
        Start-Sleep -Milliseconds 50
    }
    Write-ArxTrace "assert-fail message=$Message object=$ObjectName"
    throw "FAIL: $Message. Object still exists: $ObjectName"
}

function Open-ArxHandle {
    param([string]$Path, [switch]$Directory)
    $handle = [ArxWin32]::Open($Path, [bool]($Directory.IsPresent))
    Write-ArxTrace ("open-handle path={0} directory={1} handle={2}" -f
        $Path, [bool]($Directory.IsPresent), (Get-ArxHandleToken $handle))
    return $handle
}

function Read-ArxHandle {
    param($Handle)
    return [ArxWin32]::ReadAll($Handle)
}

function Write-ArxHandle {
    param($Handle, [string]$Text)
    [ArxWin32]::WriteAll($Handle, $Text)
}

function Close-ArxHandle {
    param(
        $handle,
        [string]$Reason = "unspecified"
    )
    if ($null -ne $handle) {
        $token = Get-ArxHandleToken $handle
        Write-ArxTrace ("dispose-begin reason={0} handle={1} isClosed={2}" -f
            $Reason, $token, $handle.IsClosed)
        try {
            $handle.Dispose()
        }
        catch {
            Write-ArxTrace ("dispose-error reason={0} handle={1}: {2}" -f
                $Reason, $token, $_.Exception.Message)
            throw
        }
        Write-ArxTrace ("dispose-end reason={0} handle={1} isClosed={2}" -f
            $Reason, $token, $handle.IsClosed)
    }
}

function Write-ArxFile {
    param([string]$Path, [string]$Text)
    # Use an explicit SafeFileHandle so Dispose is issued before the caller
    # starts inspecting object generations; do not rely on a hidden
    # File.WriteAllText creation handle.
    $handle = [ArxWin32]::Create($Path)
    Write-ArxTrace ("create-handle path={0} handle={1}" -f
        $Path, (Get-ArxHandleToken $handle))
    try {
        [ArxWin32]::WriteAll($handle, $Text)
    }
    finally {
        Close-ArxHandle $handle -Reason "create:$Path"
    }
}

function Read-ArxFile {
    param([string]$Path)
    $handle = Open-ArxHandle -Path $Path
    try {
        return Read-ArxHandle -Handle $handle
    }
    finally {
        Close-ArxHandle $handle
    }
}

[System.IO.Directory]::CreateDirectory($testRoot) | Out-Null

Write-Host "`n[1/4] Rename a file with two open handles"
$oldPath = Join-Path $testRoot "old.txt"
$newPath = Join-Path $testRoot "new.txt"
Write-ArxFile $oldPath "before"
$first = $null
$second = $null
try {
    $first = Open-ArxHandle $oldPath
    $second = Open-ArxHandle $oldPath
    $volumeFlags = [ArxWin32]::GetFileSystemFlags($first)
    $posixSupported = ($volumeFlags -band 0x00000400) -ne 0
    Write-Host ("Volume file-system flags: 0x{0:X8}; POSIX unlink/rename: {1}" -f $volumeFlags, $posixSupported)
    [ArxWin32]::Rename($first, $newPath, $false)

    Assert-Equal -Actual (Read-ArxHandle $first) -Expected "before" `
        -Message "First handle remains readable after rename"
    Assert-Equal -Actual (Read-ArxHandle $second) -Expected "before" `
        -Message "Second handle remains readable after rename"

    Write-ArxHandle $second "after"
    Assert-Equal -Actual (Read-ArxHandle $first) -Expected "after" `
        -Message "Write through renamed handle is visible to another handle"
    Assert-Equal -Actual (Read-ArxFile $newPath) -Expected "after" `
        -Message "Renamed path contains the new contents"
}
finally {
    Close-ArxHandle $first -Reason "section1-first"
    Close-ArxHandle $second -Reason "section1-second"
}

Write-ArxTrace "section1-end"
Write-Host "`n[2/4] Rename a directory with a nested file handle open"
$docsPath = Join-Path $testRoot "docs"
$subPath = Join-Path $docsPath "sub"
[System.IO.Directory]::CreateDirectory($subPath) | Out-Null
$childPath = Join-Path $subPath "file.txt"
Write-ArxFile $childPath "before-directory-rename"
$archivePath = Join-Path $testRoot "archive"
$child = $null
$directory = $null
try {
    $child = Open-ArxHandle $childPath
    $directory = Open-ArxHandle $docsPath -Directory
    [ArxWin32]::Rename($directory, $archivePath, $false)
    $movedPath = Join-Path $archivePath "sub\file.txt"

    Assert-Equal -Actual (Read-ArxHandle $child) `
        -Expected "before-directory-rename" `
        -Message "Nested handle remains readable after parent directory rename"

    Write-ArxHandle $child "after-directory-rename"
    Assert-Equal -Actual (Read-ArxFile $movedPath) `
        -Expected "after-directory-rename" `
        -Message "Nested handle writes to the renamed directory location"
}
finally {
    Close-ArxHandle $child -Reason "section2-child"
    Close-ArxHandle $directory -Reason "section2-directory"
}

Write-ArxTrace "section2-end"
Write-Host "`n[3/4] Replace a file while destination handles are open"
$sourcePath = Join-Path $testRoot "source.txt"
$targetPath = Join-Path $testRoot "target.txt"
$beforeSource = Get-ObjectSet
Write-ArxFile $sourcePath "source"
$sourceObject = Get-NewObjectName -Before $beforeSource `
    -Message "Source file creation" -Text "source"
$beforeTarget = Get-ObjectSet
Write-ArxFile $targetPath "destination"
$targetObject = Get-NewObjectName -Before $beforeTarget `
    -Message "Destination file creation" -Text "destination"
$sourceHandle = $null
$oldTarget1 = $null
$oldTarget2 = $null
try {
    $sourceHandle = Open-ArxHandle $sourcePath
    $oldTarget1 = Open-ArxHandle $targetPath
    $oldTarget2 = Open-ArxHandle $targetPath

    [ArxWin32]::Rename($sourceHandle, $targetPath, $true)

    Assert-Equal -Actual (Read-ArxHandle $oldTarget1) `
        -Expected "destination" `
        -Message "First old destination handle retains old contents"
    Assert-Equal -Actual (Read-ArxHandle $oldTarget2) `
        -Expected "destination" `
        -Message "Second old destination handle retains old contents"
    Assert-Equal -Actual (Read-ArxHandle $sourceHandle) -Expected "source" `
        -Message "Source handle follows the replacement"
    Assert-Equal -Actual (Read-ArxFile $targetPath) -Expected "source" `
        -Message "Replacement path contains source contents"

    Assert-ObjectPresent $sourceObject `
        "Source encrypted object remains while its handle is open"
    Assert-ObjectPresent $targetObject `
        "Replacement retains the displaced encrypted object"

    Close-ArxHandle $oldTarget1 -Reason "section3-old-target-1"
    $oldTarget1 = $null
    Assert-ObjectPresent $targetObject `
        "Object remains while one old destination handle is open"

    Close-ArxHandle $oldTarget2 -Reason "section3-old-target-2"
    $oldTarget2 = $null
    Assert-ObjectRemoved $targetObject `
        "Object is reclaimed after the final old destination handle closes"
}
finally {
    Close-ArxHandle $sourceHandle -Reason "section3-source"
    Close-ArxHandle $oldTarget1 -Reason "section3-old-target-1-finally"
    Close-ArxHandle $oldTarget2 -Reason "section3-old-target-2-finally"
}

Write-ArxTrace "section3-end"
Write-Host "`n[4/4] Delete a file with two open handles"
$deletePath = Join-Path $testRoot "delete.txt"
$beforeDeleteFile = Get-ObjectSet
Write-ArxFile $deletePath "contents"
$deleteObject = Get-NewObjectName -Before $beforeDeleteFile `
    -Message "Delete test file creation" -Text "contents"
$deleteHandle1 = $null
$deleteHandle2 = $null
try {
    $deleteHandle1 = Open-ArxHandle $deletePath
    $deleteHandle2 = Open-ArxHandle $deletePath

    [ArxWin32]::Delete($deleteHandle1)

    # POSIX deletion removes the name when the disposition handle closes,
    # not while that handle is still open.  Existing handles remain readable.
    Assert-Equal -Actual (Read-ArxHandle $deleteHandle1) `
        -Expected "contents" `
        -Message "Delete-requesting handle remains readable before close"
    Assert-Equal -Actual (Read-ArxHandle $deleteHandle2) `
        -Expected "contents" `
        -Message "Second handle remains readable before delete handle closes"
    Assert-ObjectPresent $deleteObject `
        "Deleted encrypted object remains while handles are open"

    Close-ArxHandle $deleteHandle1 -Reason "section4-delete-handle-1"
    $deleteHandle1 = $null
    Assert-PathMissing $deletePath `
        "Deleted pathname is removed after the delete handle closes"
    Assert-Equal -Actual (Read-ArxHandle $deleteHandle2) `
        -Expected "contents" `
        -Message "Second handle remains readable after delete"
    Assert-ObjectPresent $deleteObject `
        "Object remains after the delete handle closes"

    Close-ArxHandle $deleteHandle2 -Reason "section4-delete-handle-2"
    $deleteHandle2 = $null
    Assert-ObjectRemoved $deleteObject `
        "Object is reclaimed after the final handle closes"
}
finally {
    Close-ArxHandle $deleteHandle1 -Reason "section4-delete-handle-1-finally"
    Close-ArxHandle $deleteHandle2 -Reason "section4-delete-handle-2-finally"
}

Write-ArxTrace "section4-end"
Write-Host "`nAll Stage 3C manual checks passed."
Write-Host "Test files remain under: $testRoot"
