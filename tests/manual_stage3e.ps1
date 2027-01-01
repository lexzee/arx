[CmdletBinding()]
param(
    [string]$Mount = "V:",
    [string]$VaultObjects = ".\Vault\objects"
)

$ErrorActionPreference = "Stop"

Write-Host ("Stage 3E environment: PowerShell {0}; 64-bit process: {1}" -f
    $PSVersionTable.PSVersion, [Environment]::Is64BitProcess)
try {
    $checkoutHead = & git -C (Split-Path -Parent $PSScriptRoot) rev-parse HEAD
    if ($LASTEXITCODE -eq 0) {
        Write-Host "Harness checkout HEAD: $checkoutHead"
    }
}
catch {
    Write-Host "Harness checkout HEAD unavailable: $($_.Exception.Message)"
}

# Run against one mounted vault.  These tests exercise concurrent handles and
# flush ordering through the Windows driver.  The Stage 3E lock and shared
# namespace are process-local; two separate CLI mount processes are not a
# supported peer-mount test setup.  Peer-mount callback behavior is covered by
# the Python regression suite and remains subject to Stage 3F driver validation.
# All handles use FILE_SHARE_DELETE and DELETE access.
Add-Type -TypeDefinition @'
using System;
using System.ComponentModel;
using System.IO;
using System.Runtime.InteropServices;
using System.Text;
using System.Threading;
using System.Threading.Tasks;
using Microsoft.Win32.SafeHandles;

public static class ArxWin32
{
    private const uint DeleteAccess = 0x00010000;
    private const uint FileReadAttributes = 0x00000080;
    private const uint GenericRead = 0x80000000;
    private const uint GenericWrite = 0x40000000;
    private const uint ShareAll = 0x00000007;
    private const uint CreateNew = 1;
    private const uint OpenExisting = 3;
    private const uint FileFlagBackupSemantics = 0x02000000;
    private const uint FileFlagDeleteOnClose = 0x04000000;
    private const uint FileAttributeNormal = 0x00000080;
    private const uint FileBegin = 0;
    private const int FileDispositionInfoEx = 21;
    private const int FileRenameInfoEx = 22;
    private const uint RenameReplaceIfExists = 0x00000001;
    private const uint RenamePosixSemantics = 0x00000002;
    private const uint DispositionDelete = 0x00000001;
    private const uint DispositionPosixSemantics = 0x00000002;

    [StructLayout(LayoutKind.Sequential)]
    private struct RenameInfoEx
    {
        public uint Flags;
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

    public static SafeFileHandle Open(
        string path, bool directory, bool deleteOnClose)
    {
        uint access = DeleteAccess | (directory
            ? FileReadAttributes
            : GenericRead | GenericWrite);
        uint flags = directory ? FileFlagBackupSemantics : FileAttributeNormal;
        if (deleteOnClose)
            flags |= FileFlagDeleteOnClose;

        IntPtr handle = CreateFile(
            path, access, ShareAll, IntPtr.Zero, OpenExisting, flags,
            IntPtr.Zero);
        if (handle == new IntPtr(-1))
            throw Error("CreateFile(OpenExisting)", path);
        return new SafeFileHandle(handle, true);
    }

    public static SafeFileHandle Create(string path, bool deleteOnClose)
    {
        uint flags = FileAttributeNormal;
        if (deleteOnClose)
            flags |= FileFlagDeleteOnClose;
        IntPtr handle = CreateFile(
            path, GenericRead | GenericWrite | DeleteAccess, ShareAll,
            IntPtr.Zero, CreateNew, flags, IntPtr.Zero);
        if (handle == new IntPtr(-1))
            throw Error("CreateFile(CreateNew)", path);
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

    public static void Flush(SafeFileHandle handle)
    {
        if (!FlushFileBuffers(handle))
            throw Error("FlushFileBuffers", "handle");
    }

    public static void WriteAt(SafeFileHandle handle, long offset, string text)
    {
        byte[] bytes = Encoding.UTF8.GetBytes(text);
        if (!SetFilePointerEx(handle, offset, IntPtr.Zero, FileBegin))
            throw Error("SetFilePointerEx", "handle");
        if (bytes.Length > 0)
        {
            uint written;
            if (!WriteFile(handle, bytes, (uint)bytes.Length,
                out written, IntPtr.Zero))
                throw Error("WriteFile", "handle");
            if (written != (uint)bytes.Length)
                throw new IOException("WriteFile wrote a partial buffer");
        }
        // Deliberately do not flush here.  The harness controls flush order so
        // a stale independent buffer cannot be hidden by an implicit flush.
    }

    public static void WriteDisjointConcurrently(
        SafeFileHandle first, SafeFileHandle second)
    {
        using (var start = new ManualResetEventSlim(false))
        {
            Task firstTask = Task.Run(() =>
            {
                start.Wait();
                WriteAt(first, 0, "AB");
            });
            Task secondTask = Task.Run(() =>
            {
                start.Wait();
                WriteAt(second, 4, "EF");
            });
            start.Set();
            Task.WaitAll(firstTask, secondTask);
        }
    }

    public static void Rename(
        SafeFileHandle handle, string newPath, bool replaceIfExists)
    {
        byte[] name = Encoding.Unicode.GetBytes(newPath + "\0");
        int nameOffset = Marshal.OffsetOf(
            typeof(RenameInfoEx), "FileName").ToInt32();
        int allocationSize = Marshal.SizeOf(typeof(RenameInfoEx)) + name.Length;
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
                handle, FileRenameInfoEx, buffer, (uint)allocationSize))
                throw Error("SetFileInformationByHandle(RenameEx)", newPath);
        }
        finally
        {
            Marshal.FreeHGlobal(buffer);
        }
    }

    public static void SetDisposition(
        SafeFileHandle handle, bool delete, bool posixSemantics)
    {
        IntPtr buffer = Marshal.AllocHGlobal(4);
        try
        {
            uint flags = (delete ? DispositionDelete : 0) |
                (posixSemantics ? DispositionPosixSemantics : 0);
            Marshal.WriteInt32(buffer, (int)flags);
            if (!SetFileInformationByHandle(
                handle, FileDispositionInfoEx, buffer, 4))
                throw Error("SetFileInformationByHandle(DispositionEx)", "handle");
        }
        finally
        {
            Marshal.FreeHGlobal(buffer);
        }
    }

    public static void Delete(SafeFileHandle handle)
    {
        SetDisposition(handle, true, true);
    }

    public static void CancelDelete(SafeFileHandle handle)
    {
        // FILE_DISPOSITION_DO_NOT_DELETE is zero.  This must reach SetDelete(false)
        // before Cleanup; a later close must not delete the file.
        SetDisposition(handle, false, false);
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
$testRoot = Join-Path $mountRoot ("__stage3e_" + $guid.ToString("N"))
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

function Assert-PathPresent {
    param($Path, [string]$Message)
    $parent = [System.IO.Path]::GetDirectoryName($Path)
    $name = [System.IO.Path]::GetFileName($Path)
    for ($attempt = 0; $attempt -lt 100; $attempt++) {
        $names = @(Get-ChildItem -LiteralPath $parent -Force -Name)
        if ($names -contains $name) {
            Write-ArxTrace "assert-pass message=$Message path=$Path"
            Write-Host "PASS: $Message"
            return
        }
        Start-Sleep -Milliseconds 50
    }
    throw "FAIL: $Message. Path is missing: $Path"
}

function Assert-PathMissing {
    param($Path, [string]$Message)
    $parent = [System.IO.Path]::GetDirectoryName($Path)
    $name = [System.IO.Path]::GetFileName($Path)
    for ($attempt = 0; $attempt -lt 100; $attempt++) {
        $names = @(Get-ChildItem -LiteralPath $parent -Force -Name)
        if ($names -notcontains $name) {
            Write-ArxTrace "assert-pass message=$Message path=$Path"
            Write-Host "PASS: $Message"
            return
        }
        Start-Sleep -Milliseconds 50
    }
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
    $byteCount = [System.Text.Encoding]::UTF8.GetByteCount($Text)
    $expectedSize = if ($byteCount -eq 0) { 20 } else { $byteCount + 40 }
    $stableSnapshots = 0
    $previous = $null
    for ($attempt = 0; $attempt -lt 100; $attempt++) {
        $after = Get-ObjectSet
        $newNames = @($after.Keys | Where-Object { -not $Before.ContainsKey($_) })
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
        # A creation handle can retain both the initial empty generation and
        # the written generation until its final Close.  Select the written
        # generation by size rather than requiring only one new object name.
        if ($matchingNames.Count -eq 1 -and $stableSnapshots -ge 2) {
            Write-ArxTrace "assert-pass message=$Message object=$($matchingNames[0])"
            return $matchingNames[0]
        }
        Start-Sleep -Milliseconds 50
    }
    throw "FAIL: $Message. Expected one written object of size $expectedSize."
}

function Assert-ObjectPresent {
    param($ObjectName, [string]$Message)
    $after = Get-ObjectSet
    if (-not $after.ContainsKey($ObjectName)) {
        throw "FAIL: $Message. Object is missing: $ObjectName"
    }
    Write-Host "PASS: $Message"
}

function Assert-ObjectRemoved {
    param(
        $ObjectName,
        [string]$Message,
        [string]$RetryPath = ""
    )
    for ($attempt = 0; $attempt -lt 100; $attempt++) {
        $after = Get-ObjectSet
        if (-not $after.ContainsKey($ObjectName)) {
            Write-Host "PASS: $Message"
            return
        }
        if ($RetryPath) {
            # Each poll gives the adapter another Close callback to retry a
            # pending Windows delete-pending unlink after Dispose returns.
            Read-ArxFile $RetryPath | Out-Null
        }
        Start-Sleep -Milliseconds 50
    }
    throw "FAIL: $Message. Object still exists: $ObjectName"
}

function Assert-NoNewObjects {
    param($Before, [string]$Message)
    for ($attempt = 0; $attempt -lt 100; $attempt++) {
        $after = Get-ObjectSet
        $newNames = @($after.Keys | Where-Object { -not $Before.ContainsKey($_) })
        if ($newNames.Count -eq 0) {
            Write-Host "PASS: $Message"
            return
        }
        Start-Sleep -Milliseconds 50
    }
    $details = @($newNames | ForEach-Object { $_ }) -join ', '
    throw "FAIL: $Message. New objects remain: $details"
}

function Open-ArxHandle {
    param(
        [string]$Path,
        [switch]$Directory,
        [switch]$DeleteOnClose
    )
    $handle = [ArxWin32]::Open(
        $Path, [bool]($Directory.IsPresent), [bool]($DeleteOnClose.IsPresent))
    Write-ArxTrace ("open-handle path={0} directory={1} deleteOnClose={2} handle={3}" -f
        $Path, [bool]($Directory.IsPresent), [bool]($DeleteOnClose.IsPresent),
        (Get-ArxHandleToken $handle))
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
    param($Handle, [string]$Reason = "unspecified")
    if ($null -ne $Handle) {
        $token = Get-ArxHandleToken $Handle
        Write-ArxTrace ("dispose-begin reason={0} handle={1}" -f $Reason, $token)
        $Handle.Dispose()
        Write-ArxTrace ("dispose-end reason={0} handle={1}" -f $Reason, $token)
    }
}

function Write-ArxFile {
    param([string]$Path, [string]$Text)
    $handle = [ArxWin32]::Create($Path, $false)
    try {
        [ArxWin32]::WriteAll($handle, $Text)
    }
    finally {
        Close-ArxHandle $handle -Reason "create:$Path"
    }
}

function Read-ArxFile {
    param([string]$Path)
    $handle = Open-ArxHandle $Path
    try {
        return Read-ArxHandle $handle
    }
    finally {
        Close-ArxHandle $handle -Reason "read:$Path"
    }
}

[System.IO.Directory]::CreateDirectory($testRoot) | Out-Null

Write-Host "`n[1/3] Concurrent disjoint writes through two handles"
$disjointPath = Join-Path $testRoot "disjoint.txt"
Write-ArxFile $disjointPath "abcdef"
$left = $null
$right = $null
try {
    $left = Open-ArxHandle $disjointPath
    $right = Open-ArxHandle $disjointPath
    [ArxWin32]::WriteDisjointConcurrently($left, $right)
    [ArxWin32]::Flush($left)
    [ArxWin32]::Flush($right)
}
finally {
    Close-ArxHandle $right -Reason "stage3e-disjoint-right"
    Close-ArxHandle $left -Reason "stage3e-disjoint-left"
}
Assert-Equal (Read-ArxFile $disjointPath) "ABcdEF" `
    "Concurrent disjoint writes preserve both ranges"

Write-Host "`n[2/3] Overlapping writes use last-write order across flushes"
$overlapPath = Join-Path $testRoot "overlap.txt"
Write-ArxFile $overlapPath "abcdef"
$left = $null
$right = $null
try {
    $left = Open-ArxHandle $overlapPath
    $right = Open-ArxHandle $overlapPath
    [ArxWin32]::WriteAt($left, 1, "LEFT")
    # RIGHT is the last overlapping write.  Flush the older left buffer last;
    # a correct shared buffer must not let that stale flush replace RIGHT.
    [ArxWin32]::WriteAt($right, 1, "RIGHT")
    [ArxWin32]::Flush($right)
    [ArxWin32]::Flush($left)
}
finally {
    Close-ArxHandle $right -Reason "stage3e-overlap-right"
    Close-ArxHandle $left -Reason "stage3e-overlap-left"
}
Assert-Equal (Read-ArxFile $overlapPath) "aRIGHT" `
    "Overlapping writes retain the last write despite stale flush order"

Write-Host "`n[3/3] Flush generations retain objects until final handle close"
$lifetimePath = Join-Path $testRoot "lifetime.txt"
$beforeLifetime = Get-ObjectSet
Write-ArxFile $lifetimePath "before"
$oldObject = Get-NewObjectName -Before $beforeLifetime `
    -Message "Stage 3E lifetime fixture" -Text "before"
$left = $null
$right = $null
try {
    $left = Open-ArxHandle $lifetimePath
    $right = Open-ArxHandle $lifetimePath
    Write-ArxHandle $left "after"
    Assert-ObjectPresent $oldObject `
        "Old generation remains while the peer handle is open"
    Close-ArxHandle $left -Reason "stage3e-lifetime-first-close"
    $left = $null
    Assert-ObjectPresent $oldObject `
        "Old generation remains after one of two handles closes"
}
finally {
    Close-ArxHandle $right -Reason "stage3e-lifetime-final-close"
    Close-ArxHandle $left -Reason "stage3e-lifetime-first-finally"
}
# Dispose can return before WinFsp completes Cleanup/Close.  Reading and
# closing the current generation provides subsequent adapter callbacks to
# retry a pending Windows delete-pending unlink after the final handle closes.
Assert-Equal (Read-ArxFile $lifetimePath) "after" `
    "The replacement generation is current before reclamation"
Assert-ObjectRemoved $oldObject `
    -Message "Final handle close and subsequent cleanup retries reclaim the retired generation" `
    -RetryPath $lifetimePath

Write-ArxTrace "all-stage3e-checks-passed"
Write-Host "`nAll Stage 3E manual checks passed."
Write-Host "Test files remain under: $testRoot"
