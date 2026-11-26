# Creates "DubSync.lnk" beside DubSyncGUI.py: pythonw (no console window) + the app icon.
$root = Split-Path -Parent $PSScriptRoot
$pyw = Join-Path $root ".venv\Scripts\pythonw.exe"
if (-not (Test-Path $pyw)) {
    $p = (Get-Command pythonw.exe -ErrorAction SilentlyContinue)
    if (-not $p) { Write-Host "pythonw.exe not found: no shortcut made"; exit 0 }
    $pyw = $p.Source
}
$s = (New-Object -ComObject WScript.Shell).CreateShortcut((Join-Path $root "DubSync.lnk"))
$s.TargetPath = $pyw
$s.Arguments = '"' + (Join-Path $root "DubSyncGUI.py") + '"'
$s.WorkingDirectory = $root
$s.IconLocation = (Join-Path $root "dubsync\icons\dubsync.ico")
$s.Description = "DubSync"
$s.Save()
Write-Host "Shortcut: $(Join-Path $root 'DubSync.lnk')"
