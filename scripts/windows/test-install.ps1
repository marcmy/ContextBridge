# Exercise Windows Installer under a clean Windows account. Refuse to replace an installation.
param([string]$Python = "python")
$ErrorActionPreference = "Stop"
$root = (Resolve-Path "$PSScriptRoot\..\..").Path
$msi = (Resolve-Path "$root\dist\ContextBridge-Setup-x64.msi").Path
$folder = Join-Path $env:LOCALAPPDATA "Programs\ContextBridge"
$shortcut = Join-Path ([Environment]::GetFolderPath("Programs")) "ContextBridge.lnk"
if ((Test-Path $folder) -or (Test-Path $shortcut)) {
    throw "Use a clean test account. ContextBridge is already present."
}

function Invoke-InstallerCheck([string]$operation) {
    $log = Join-Path $root "build\msi-$operation.log"
    $arguments = "/$operation ""$msi"" /qn /norestart /L*v ""$log"""
    $process = Start-Process msiexec.exe -ArgumentList $arguments -Wait -PassThru
    if ($process.ExitCode -ne 0) {
        Get-Content $log -Tail 25
        throw "Windows Installer failed with code $($process.ExitCode). See $log"
    }
}

Invoke-InstallerCheck "i"
try {
    if (-not (Test-Path $shortcut)) { throw "Missing Start menu shortcut" }
    $link = (New-Object -ComObject WScript.Shell).CreateShortcut($shortcut)
    if ($link.TargetPath -ne "$folder\ContextBridge.exe") { throw "Unexpected shortcut target" }
    & $Python "$PSScriptRoot\check.py" $link.TargetPath
    if ($LASTEXITCODE -ne 0) { throw "Installed app verification failed" }
} finally {
    Invoke-InstallerCheck "x"
}
if ((Test-Path $shortcut) -or (Test-Path "$folder\ContextBridge.exe")) {
    throw "Uninstall left the shortcut or executable behind"
}
Write-Output "Install, shortcut, startup, SDK and uninstall passed."
