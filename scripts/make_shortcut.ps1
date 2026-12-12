# Creates an "altdock" shortcut on your Desktop and in the Start menu.
# It opens altdock WITHOUT a console window and uses the altdock icon. (Older versions also made a
# "Quit altdock" shortcut; running this script removes it. Use Quit in the window instead.)
#   powershell -ExecutionPolicy Bypass -File scripts\make_shortcut.ps1            # exe if built, else python
#   powershell -ExecutionPolicy Bypass -File scripts\make_shortcut.ps1 -Target python
param([ValidateSet("auto", "exe", "python")][string]$Target = "auto")
$ErrorActionPreference = "Stop"

$root = Split-Path $PSScriptRoot -Parent
$exe = Join-Path $root "dist\altdock.exe"
$pythonw = Join-Path $root ".venv\Scripts\pythonw.exe"   # pythonw = Python without a console window
$icon = Join-Path $root "assets\altdock.ico"

if ($Target -eq "auto") {
    if (Test-Path $exe) { $Target = "exe" } else { $Target = "python" }
}
if ($Target -eq "exe") {
    if (-not (Test-Path $exe)) { throw "dist\altdock.exe was not found. Run build-exe.bat first." }
    $program = $exe
    $baseArguments = ""
    $workdir = Split-Path $exe
} else {
    if (-not (Test-Path $pythonw)) { throw ".venv\Scripts\pythonw.exe was not found. Run check.bat first." }
    $program = $pythonw
    $baseArguments = "-m altdock"
    $workdir = $root
}

$shell = New-Object -ComObject WScript.Shell
function New-AltdockShortcut($folder, $name, $command, $description) {
    $path = Join-Path $folder "$name.lnk"
    $link = $shell.CreateShortcut($path)
    $link.TargetPath = $program
    $link.Arguments = ("$baseArguments $command").Trim()
    $link.WorkingDirectory = $workdir
    $link.IconLocation = "$icon,0"
    $link.Description = $description
    $link.WindowStyle = 7   # minimised: no flash of a window
    $link.Save()
    Write-Host "Created $path"
}

$desktop = [Environment]::GetFolderPath("Desktop")
$startMenu = Join-Path $env:APPDATA "Microsoft\Windows\Start Menu\Programs"
foreach ($folder in @($desktop, $startMenu)) {
    New-AltdockShortcut $folder "altdock" "ui" "Open altdock"
    $old = Join-Path $folder "Quit altdock.lnk"
    if (Test-Path $old) {
        Remove-Item $old -Force
        Write-Host "Removed $old"
    }
}
Write-Host "`nUsing: $Target ($program)"
# Windows caches shortcut icons by path, so a new altdock.ico can keep showing the old picture.
# Ask Explorer to rebuild its icon cache (harmless if it is not available).
try { & "$env:windir\System32\ie4uinit.exe" -show } catch { }
Write-Host "If the icon still looks old: unpin and re-pin the shortcut, or restart Explorer."
