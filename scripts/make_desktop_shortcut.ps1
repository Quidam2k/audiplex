# #7629 Create an Audiplex desktop shortcut.
# Usage: .\scripts\make_desktop_shortcut.ps1 [-Url <url>] [-WhatIf]
param([string]$Url = "http://localhost:8100/web/", [switch]$WhatIf)

Set-StrictMode -Version Latest
$ErrorActionPreference = "Stop"
$iconPath = Join-Path $PSScriptRoot "..\server\audiplex\web\audiplex.ico"
if (-not (Test-Path -LiteralPath $iconPath -PathType Leaf)) { throw "Audiplex icon is missing. Please run server/scripts/make_web_icons.py first." }
$ico = (Resolve-Path -LiteralPath $iconPath).ProviderPath

$chromePath = "Google\Chrome\Application\chrome.exe"
$edgePath = "Microsoft\Edge\Application\msedge.exe"
$browser = foreach ($candidate in @(
    @{ Root = $env:ProgramFiles; Path = $chromePath }
    @{ Root = ${env:ProgramFiles(x86)}; Path = $chromePath }
    @{ Root = $env:LOCALAPPDATA; Path = $chromePath }
    @{ Root = ${env:ProgramFiles(x86)}; Path = $edgePath }
    @{ Root = $env:ProgramFiles; Path = $edgePath }
)) {
    if (-not $candidate.Root) { continue }
    $path = Join-Path $candidate.Root $candidate.Path
    if (Test-Path -LiteralPath $path -PathType Leaf) {
        $path
        break
    }
}
if (-not $browser) { throw "Google Chrome or Microsoft Edge is required. Neither was found in its standard install locations." }

$desktop = [Environment]::GetFolderPath("Desktop")
if (-not $desktop) { throw "The current user's desktop folder could not be found." }
$shortcutPath = "$desktop\Audiplex.lnk"
$arguments = "--app=$Url"
$iconLocation = "$ico,0"
$workingDirectory = Split-Path -LiteralPath $browser
if ($WhatIf) {
    Write-Output "Would write $shortcutPath (Description = Audiplex, WorkingDirectory = $workingDirectory)"
    Write-Output "TargetPath = $browser", "Arguments = $arguments", "IconLocation = $iconLocation"
    return
}
$shell = New-Object -ComObject WScript.Shell
$shortcut = $shell.CreateShortcut($shortcutPath)
$shortcut.TargetPath = $browser
$shortcut.Arguments = $arguments
$shortcut.IconLocation = $iconLocation
$shortcut.Description = "Audiplex"
$shortcut.WorkingDirectory = $workingDirectory
$shortcut.Save()
$saved = $shell.CreateShortcut($shortcutPath)
Write-Output "TargetPath = $($saved.TargetPath)", "Arguments = $($saved.Arguments)", "IconLocation = $($saved.IconLocation)"
