<#
  Creates a "Gear Scout" shortcut that starts PoE2 Gear Scout with its own icon.

  Default: puts the shortcut on the current user's desktop and points it at
  Start_Gear_Scout.bat in the install folder (the folder above this script).

    powershell -NoProfile -ExecutionPolicy Bypass -File tools\create_shortcut.ps1
    powershell -NoProfile -ExecutionPolicy Bypass -File tools\create_shortcut.ps1 -Destination "C:\some\folder"

  Uses only Windows' built-in WScript.Shell COM object. Safe to run again: it
  overwrites the existing shortcut.
#>
param(
    [string]$InstallDir = (Split-Path -Parent $PSScriptRoot),
    [string]$Destination = [Environment]::GetFolderPath("Desktop"),
    [string]$Name = "Gear Scout"
)

$ErrorActionPreference = "Stop"
$InstallDir = (Resolve-Path -LiteralPath $InstallDir).Path
$target = Join-Path $InstallDir "Start_Gear_Scout.bat"
$icon = Join-Path $InstallDir "assets\app.ico"

if (-not (Test-Path -LiteralPath $target)) { throw "Start_Gear_Scout.bat not found in $InstallDir" }
if (-not (Test-Path -LiteralPath $Destination)) { New-Item -ItemType Directory -Path $Destination | Out-Null }

$lnkPath = Join-Path $Destination ($Name + ".lnk")
$shell = New-Object -ComObject WScript.Shell
$lnk = $shell.CreateShortcut($lnkPath)
$lnk.TargetPath = $target
$lnk.WorkingDirectory = $InstallDir
$lnk.WindowStyle = 7            # start minimized: hides the brief console flash from the .bat
$lnk.Description = "PoE2 Gear Scout: is it an upgrade? What should I craft?"
if (Test-Path -LiteralPath $icon) { $lnk.IconLocation = "$icon,0" }
$lnk.Save()

Write-Output "Shortcut created: $lnkPath"
