# MediaVault Desktop Application - Shortcut Generator
$scriptDir = Split-Path -Parent $MyInvocation.MyCommand.Definition
$rootDir = (Get-Item $scriptDir).Parent.FullName

$pythonw = Join-Path $rootDir "backend\.venv\Scripts\pythonw.exe"
$targetScript = Join-Path $rootDir "scripts\desktop_app.py"

if (-not (Test-Path $pythonw)) {
    Write-Error "Virtualenv pythonw.exe not found at $pythonw"
    exit 1
}

$wsh = New-Object -ComObject WScript.Shell

# 1. Create shortcut in project root
$rootShortcutPath = Join-Path $rootDir "MediaVault.lnk"
$sc = $wsh.CreateShortcut($rootShortcutPath)
$sc.TargetPath = $pythonw
$sc.Arguments = "`"$targetScript`""
$sc.WorkingDirectory = $rootDir
$sc.Description = "MediaVault Desktop Application"
$sc.Save()
Write-Host "Created shortcut: $rootShortcutPath"

# 2. Try creating shortcut on user's Desktop folders if accessible
$candidateDesktops = @(
    [System.Environment]::GetFolderPath('Desktop'),
    (Join-Path $env:USERPROFILE "Desktop")
) | Where-Object { $_ -and (Test-Path $_ -ErrorAction SilentlyContinue) } | Select-Object -Unique

foreach ($desktopDir in $candidateDesktops) {
    try {
        $desktopShortcutPath = Join-Path $desktopDir "MediaVault.lnk"
        $scDesktop = $wsh.CreateShortcut($desktopShortcutPath)
        $scDesktop.TargetPath = $pythonw
        $scDesktop.Arguments = "`"$targetScript`""
        $scDesktop.WorkingDirectory = $rootDir
        $scDesktop.Description = "MediaVault Desktop Application"
        $scDesktop.Save()
        Write-Host "Created desktop shortcut: $desktopShortcutPath"
    } catch {
        Write-Warning "Could not write to Desktop folder $desktopDir : $_"
    }
}
