[CmdletBinding()]
param(
    [ValidateSet("Release", "Debug")]
    [string]$Configuration = "Release",

    [string]$OutputDirectory
)

Set-StrictMode -Version Latest
$ErrorActionPreference = "Stop"

function Stop-Build {
    param(
        [Parameter(Mandatory = $true)]
        [string]$Message
    )

    throw "Capture probe build failed: $Message"
}

function Invoke-BuildTool {
    param(
        [Parameter(Mandatory = $true)]
        [string]$FilePath,

        [Parameter(Mandatory = $true)]
        [string[]]$ArgumentList,

        [Parameter(Mandatory = $true)]
        [string]$Description
    )

    & $FilePath @ArgumentList
    if ($LASTEXITCODE -ne 0) {
        Stop-Build "$Description exited with code $LASTEXITCODE."
    }
}

function Find-VsWhere {
    $command = Get-Command "vswhere.exe" -CommandType Application -ErrorAction SilentlyContinue |
        Select-Object -First 1
    if ($null -ne $command) {
        return $command.Source
    }

    $candidates = @()
    $programFilesX86 = [Environment]::GetFolderPath(
        [Environment+SpecialFolder]::ProgramFilesX86
    )
    $programFiles = [Environment]::GetFolderPath(
        [Environment+SpecialFolder]::ProgramFiles
    )

    if (-not [string]::IsNullOrWhiteSpace($programFilesX86)) {
        $candidates += Join-Path $programFilesX86 `
            "Microsoft Visual Studio\Installer\vswhere.exe"
    }
    if (-not [string]::IsNullOrWhiteSpace($programFiles)) {
        $candidates += Join-Path $programFiles `
            "Microsoft Visual Studio\Installer\vswhere.exe"
    }

    foreach ($candidate in $candidates) {
        if (Test-Path -LiteralPath $candidate -PathType Leaf) {
            return $candidate
        }
    }

    return $null
}

function Import-MsvcEnvironment {
    param(
        [Parameter(Mandatory = $true)]
        [string]$VsDevCmd
    )

    $command = "call `"$VsDevCmd`" -no_logo -arch=x64 -host_arch=x64 >nul && set"
    $environmentLines = & $env:ComSpec /d /s /c $command
    if ($LASTEXITCODE -ne 0) {
        Stop-Build (
            "Visual Studio's x64 developer environment could not be initialized. " +
            "Open Visual Studio Installer, repair the installation, and ensure " +
            "'Desktop development with C++' is selected."
        )
    }

    foreach ($line in $environmentLines) {
        $separator = $line.IndexOf("=")
        if ($separator -le 0) {
            continue
        }

        $name = $line.Substring(0, $separator)
        $value = $line.Substring($separator + 1)
        [Environment]::SetEnvironmentVariable($name, $value, "Process")
    }
}

$projectRoot = $PSScriptRoot
$sourcePath = Join-Path $projectRoot "src\capture_probe.cpp"
$testHostSourcePath = Join-Path $projectRoot "src\test_host.cpp"
$minHookRoot = Join-Path $projectRoot "third_party\minhook"
$minHookInclude = Join-Path $minHookRoot "include"

$minHookSources = @(
    (Join-Path $minHookRoot "src\buffer.c"),
    (Join-Path $minHookRoot "src\hook.c"),
    (Join-Path $minHookRoot "src\trampoline.c"),
    (Join-Path $minHookRoot "src\hde\hde64.c")
)

if (-not (Test-Path -LiteralPath $sourcePath -PathType Leaf)) {
    Stop-Build "Native source was not found at '$sourcePath'."
}
if (-not (Test-Path -LiteralPath $testHostSourcePath -PathType Leaf)) {
    Stop-Build "Native test host source was not found at '$testHostSourcePath'."
}

$minHookHeader = Join-Path $minHookInclude "MinHook.h"
if (-not (Test-Path -LiteralPath $minHookHeader -PathType Leaf)) {
    Stop-Build (
        "Vendored MinHook headers were not found at '$minHookHeader'. " +
        "Restore native/capture_probe/third_party/minhook before building."
    )
}

foreach ($minHookSource in $minHookSources) {
    if (-not (Test-Path -LiteralPath $minHookSource -PathType Leaf)) {
        Stop-Build (
            "Vendored MinHook is incomplete; expected source '$minHookSource'. " +
            "Restore native/capture_probe/third_party/minhook before building."
        )
    }
}

$vsWhere = Find-VsWhere
if ([string]::IsNullOrWhiteSpace($vsWhere)) {
    Stop-Build (
        "vswhere.exe was not found. Install Visual Studio or Visual Studio Build " +
        "Tools and select the 'Desktop development with C++' workload, including " +
        "the x64 MSVC toolset and a Windows 10/11 SDK."
    )
}

$vcComponent = "Microsoft.VisualStudio.Component.VC.Tools.x86.x64"
$installationPath = & $vsWhere `
    -latest `
    -prerelease `
    -products "*" `
    -requires $vcComponent `
    -property installationPath

if ($LASTEXITCODE -ne 0) {
    Stop-Build "vswhere.exe exited with code $LASTEXITCODE."
}

$installationPath = $installationPath | Select-Object -First 1
if ([string]::IsNullOrWhiteSpace($installationPath)) {
    $anyInstallation = & $vsWhere `
        -latest `
        -prerelease `
        -products "*" `
        -property installationPath |
        Select-Object -First 1

    if (-not [string]::IsNullOrWhiteSpace($anyInstallation)) {
        Stop-Build (
            "Visual Studio was found at '$anyInstallation', but its x64 MSVC " +
            "compiler is missing. Open Visual Studio Installer, choose Modify, " +
            "and install 'Desktop development with C++'."
        )
    }

    Stop-Build (
        "No Visual Studio installation with the x64 MSVC compiler was found. " +
        "Install Visual Studio Build Tools with 'Desktop development with C++'."
    )
}

$installationPath = $installationPath.Trim()
$vsDevCmd = Join-Path $installationPath "Common7\Tools\VsDevCmd.bat"
if (-not (Test-Path -LiteralPath $vsDevCmd -PathType Leaf)) {
    Stop-Build (
        "The Visual Studio installation at '$installationPath' is incomplete: " +
        "'$vsDevCmd' is missing. Repair it through Visual Studio Installer."
    )
}

Write-Host "Using Visual Studio: $installationPath"
Import-MsvcEnvironment -VsDevCmd $vsDevCmd

$clCommand = Get-Command "cl.exe" -CommandType Application -ErrorAction SilentlyContinue |
    Select-Object -First 1
$linkCommand = Get-Command "link.exe" -CommandType Application -ErrorAction SilentlyContinue |
    Select-Object -First 1

if ($null -eq $clCommand -or $null -eq $linkCommand) {
    Stop-Build (
        "cl.exe or link.exe was unavailable after initializing Visual Studio. " +
        "Install the x64 MSVC tools from the 'Desktop development with C++' workload."
    )
}

if ($env:VSCMD_ARG_TGT_ARCH -ne "x64") {
    Stop-Build (
        "Visual Studio initialized target architecture '$env:VSCMD_ARG_TGT_ARCH' " +
        "instead of x64."
    )
}

$sdkDirectory = [Environment]::GetEnvironmentVariable("WindowsSdkDir", "Process")
$sdkVersion = [Environment]::GetEnvironmentVariable("WindowsSDKVersion", "Process")
$rcCommand = Get-Command "rc.exe" -CommandType Application -ErrorAction SilentlyContinue |
    Select-Object -First 1

if (
    [string]::IsNullOrWhiteSpace($sdkDirectory) -or
    [string]::IsNullOrWhiteSpace($sdkVersion) -or
    $null -eq $rcCommand
) {
    Stop-Build (
        "A Windows 10/11 SDK was not initialized. Open Visual Studio Installer, " +
        "modify the C++ workload, and add a Windows SDK."
    )
}

$sdkVersion = $sdkVersion.Trim().TrimEnd([char[]]"\/")
$sdkIncludeRoot = Join-Path (Join-Path $sdkDirectory "Include") $sdkVersion
$sdkLibraryRoot = Join-Path (Join-Path $sdkDirectory "Lib") $sdkVersion
$requiredSdkFiles = @(
    (Join-Path $sdkIncludeRoot "um\Windows.h"),
    (Join-Path $sdkIncludeRoot "um\d3d11.h"),
    (Join-Path $sdkIncludeRoot "shared\dxgi.h"),
    (Join-Path $sdkLibraryRoot "um\x64\d3d11.lib"),
    (Join-Path $sdkLibraryRoot "um\x64\d3dcompiler.lib"),
    (Join-Path $sdkLibraryRoot "um\x64\dxgi.lib"),
    (Join-Path $sdkLibraryRoot "um\x64\dxguid.lib")
)

foreach ($sdkFile in $requiredSdkFiles) {
    if (-not (Test-Path -LiteralPath $sdkFile -PathType Leaf)) {
        Stop-Build (
            "The active Windows SDK ($sdkVersion) is missing '$sdkFile'. " +
            "Repair or add a complete Windows 10/11 SDK through Visual Studio Installer."
        )
    }
}

$buildDirectory = if ([string]::IsNullOrWhiteSpace($OutputDirectory)) {
    Join-Path $projectRoot "build\x64"
}
else {
    [System.IO.Path]::GetFullPath($OutputDirectory)
}
$objectDirectory = Join-Path $buildDirectory "obj\$Configuration"
New-Item -ItemType Directory -Path $objectDirectory -Force | Out-Null

$outputDll = Join-Path $buildDirectory "SourceRenderFlowCapture.dll"
$outputPdb = Join-Path $buildDirectory "SourceRenderFlowCapture.pdb"
$outputLibrary = Join-Path $buildDirectory "SourceRenderFlowCapture.lib"
$compilerPdb = Join-Path $objectDirectory "SourceRenderFlowCapture-compile.pdb"
$testTargetDirectory = Join-Path $buildDirectory `
    "test-target\Momentum Mod Playtest\bin\win64"
$testHostExecutable = Join-Path $testTargetDirectory "momentum.exe"
$testHostPdb = Join-Path $testTargetDirectory "momentum.pdb"

$commonCompilerArguments = @(
    "/nologo",
    "/c",
    "/W4",
    "/utf-8",
    "/DUNICODE",
    "/D_UNICODE",
    "/D_CRT_SECURE_NO_WARNINGS",
    "/I$minHookInclude"
)

if ($Configuration -eq "Release") {
    $configurationCompilerArguments = @(
        "/O2",
        "/Ob2",
        "/MD",
        "/Zi",
        "/DNDEBUG"
    )
} else {
    $configurationCompilerArguments = @(
        "/Od",
        "/RTC1",
        "/MDd",
        "/Zi",
        "/D_DEBUG"
    )
}

$objects = @()
foreach ($minHookSource in $minHookSources) {
    $baseName = [IO.Path]::GetFileNameWithoutExtension($minHookSource)
    $objectPath = Join-Path $objectDirectory "minhook_$baseName.obj"
    $arguments = @(
        $commonCompilerArguments
        $configurationCompilerArguments
        "/TC"
        "/Fd$compilerPdb"
        "/Fo$objectPath"
        $minHookSource
    )

    Write-Host "Compiling MinHook: $([IO.Path]::GetFileName($minHookSource))"
    Invoke-BuildTool `
        -FilePath $clCommand.Source `
        -ArgumentList $arguments `
        -Description "Compiling '$minHookSource'"
    $objects += $objectPath
}

$captureObject = Join-Path $objectDirectory "capture_probe.obj"
$captureArguments = @(
    $commonCompilerArguments
    $configurationCompilerArguments
    "/TP",
    "/EHsc",
    "/std:c++20",
    "/Zc:__cplusplus",
    "/Fd$compilerPdb",
    "/Fo$captureObject",
    $sourcePath
)

Write-Host "Compiling capture probe ($Configuration, x64)"
Invoke-BuildTool `
    -FilePath $clCommand.Source `
    -ArgumentList $captureArguments `
    -Description "Compiling '$sourcePath'"
$objects += $captureObject

$linkArguments = @(
    "/NOLOGO",
    "/DLL",
    "/MACHINE:X64",
    "/INCREMENTAL:NO",
    "/OUT:$outputDll",
    "/PDB:$outputPdb",
    "/IMPLIB:$outputLibrary"
)

if ($Configuration -eq "Release") {
    $linkArguments += @("/DEBUG:FULL", "/OPT:REF", "/OPT:ICF")
} else {
    $linkArguments += @("/DEBUG:FULL")
}

$linkArguments += $objects
$linkArguments += @(
    "d3d11.lib",
    "d3dcompiler.lib",
    "dxgi.lib",
    "dxguid.lib",
    "shell32.lib",
    "user32.lib",
    "gdi32.lib",
    "ole32.lib",
    "advapi32.lib"
)

Write-Host "Linking $outputDll"
Invoke-BuildTool `
    -FilePath $linkCommand.Source `
    -ArgumentList $linkArguments `
    -Description "Linking SourceRenderFlowCapture.dll"

if (-not (Test-Path -LiteralPath $outputDll -PathType Leaf)) {
    Stop-Build "The linker reported success, but '$outputDll' was not created."
}

New-Item -ItemType Directory -Path $testTargetDirectory -Force | Out-Null
$testHostObject = Join-Path $objectDirectory "test_host.obj"
$testHostCompilerPdb = Join-Path $objectDirectory "test_host-compile.pdb"
$testHostCompileArguments = @(
    $commonCompilerArguments
    $configurationCompilerArguments
    "/TP",
    "/EHsc",
    "/std:c++20",
    "/Zc:__cplusplus",
    "/Fd$testHostCompilerPdb",
    "/Fo$testHostObject",
    $testHostSourcePath
)

Write-Host "Compiling D3D11 test host ($Configuration, x64)"
Invoke-BuildTool `
    -FilePath $clCommand.Source `
    -ArgumentList $testHostCompileArguments `
    -Description "Compiling '$testHostSourcePath'"

$testHostLinkArguments = @(
    "/NOLOGO",
    "/MACHINE:X64",
    "/INCREMENTAL:NO",
    "/SUBSYSTEM:CONSOLE",
    "/OUT:$testHostExecutable",
    "/PDB:$testHostPdb",
    $testHostObject,
    "d3d11.lib",
    "dxgi.lib",
    "user32.lib",
    "gdi32.lib"
)
if ($Configuration -eq "Release") {
    $testHostLinkArguments += @("/DEBUG:FULL", "/OPT:REF", "/OPT:ICF")
} else {
    $testHostLinkArguments += @("/DEBUG:FULL")
}

Write-Host "Linking $testHostExecutable"
Invoke-BuildTool `
    -FilePath $linkCommand.Source `
    -ArgumentList $testHostLinkArguments `
    -Description "Linking the D3D11 test host"

if (-not (Test-Path -LiteralPath $testHostExecutable -PathType Leaf)) {
    Stop-Build (
        "The linker reported success, but test host '$testHostExecutable' " +
        "was not created."
    )
}

Write-Host ""
Write-Host "Build succeeded ($Configuration, x64):"
Write-Host "  $outputDll"
Write-Host "  $testHostExecutable"
