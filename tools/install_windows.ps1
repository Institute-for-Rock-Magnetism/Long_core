# Install (or reinstall) the built Long Core Control app for the current user.
#
# Copies dist\Long Core Control into %LOCALAPPDATA%\Programs\Long Core Control and
# points the Start menu and desktop shortcuts at it. The install path never
# changes, so a taskbar pin keeps working after every reinstall.
#
#   python -m PyInstaller LongCoreControl.spec --noconfirm --clean
#   powershell -NoProfile -ExecutionPolicy Bypass -File tools\install_windows.ps1
#
# Settings, logs and data live in %LOCALAPPDATA%\Institute for Rock Magnetism and
# are kept. Run it from a normal Windows session (not inside a packaged app such
# as the Claude desktop app, whose AppData writes are redirected to a private copy).

param(
    [string]$Source = (Join-Path $PSScriptRoot "..\dist\Long Core Control"),
    [string]$Destination = (Join-Path $env:LOCALAPPDATA "Programs\Long Core Control"),
    [string]$LogFile = ""
)

$ErrorActionPreference = "Stop"
$name = "Long Core Control"

function Write-Step([string]$text) {
    $line = "$(Get-Date -Format s)  $text"
    Write-Output $line
    if ($LogFile) { Add-Content -LiteralPath $LogFile -Value $line -Encoding utf8 }
}

try {
    $Source = (Resolve-Path -LiteralPath $Source).Path
    $exeSource = Join-Path $Source "$name.exe"
    if (-not (Test-Path -LiteralPath $exeSource)) { throw "No build found at $exeSource. Build it first with PyInstaller." }

    # Close the running app so its files can be replaced.
    $running = Get-Process -Name $name -ErrorAction SilentlyContinue
    if ($running) {
        Write-Step "Closing $($running.Count) running copy(ies) of $name"
        $running | Stop-Process -Force
        Start-Sleep -Seconds 2
    }

    Write-Step "Copying $Source -> $Destination"
    New-Item -ItemType Directory -Force -Path $Destination | Out-Null
    & robocopy.exe $Source $Destination /MIR /NFL /NDL /NJH /NJS /NP /R:2 /W:1 | Out-Null
    if ($LASTEXITCODE -ge 8) { throw "robocopy failed with exit code $LASTEXITCODE" }

    $exe = Join-Path $Destination "$name.exe"
    $shell = New-Object -ComObject WScript.Shell
    $shortcuts = @(
        (Join-Path ([Environment]::GetFolderPath("Programs")) "$name.lnk"),
        (Join-Path ([Environment]::GetFolderPath("Desktop")) "$name.lnk")
    )
    foreach ($path in $shortcuts) {
        $link = $shell.CreateShortcut($path)
        $link.TargetPath = $exe
        $link.WorkingDirectory = $Destination
        $link.IconLocation = "$exe,0"
        $link.Description = "Long Core Control (U-channel magnetometer)"
        $link.Save()
        Write-Step "Shortcut: $path"
    }
    # Hardware shortcut: the same app with LONG_CORE_HARDWARE=1, the operator's
    # explicit consent to open the serial ports. Motion still needs confirmation
    # on the Motor page for every move.
    $hardwareShortcuts = @(
        (Join-Path ([Environment]::GetFolderPath("Programs")) "$name (hardware).lnk"),
        (Join-Path ([Environment]::GetFolderPath("Desktop")) "$name (hardware).lnk")
    )
    foreach ($path in $hardwareShortcuts) {
        $link = $shell.CreateShortcut($path)
        $link.TargetPath = $env:ComSpec
        $link.Arguments = "/c set LONG_CORE_HARDWARE=1&& start `"`" `"$exe`""
        $link.WorkingDirectory = $Destination
        $link.IconLocation = "$exe,0"
        $link.WindowStyle = 7
        $link.Description = "Long Core Control with the instrument ports enabled (LONG_CORE_HARDWARE=1)"
        $link.Save()
        Write-Step "Shortcut: $path"
    }
    $version = (Get-Item -LiteralPath $exe).LastWriteTime.ToString("s")
    Write-Step "Installed $exe (built $version)"
}
catch {
    Write-Step "FAILED: $($_.Exception.Message)"
    exit 1
}
