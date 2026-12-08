# Installs LayerProof for the current user (no admin rights needed).
# Copies the program to %LOCALAPPDATA%\Programs\LayerProof and adds Start menu and desktop shortcuts.
$ErrorActionPreference = 'Stop'
$src = Join-Path $PSScriptRoot 'LayerProof'
if (-not (Test-Path (Join-Path $src 'LayerProof.exe'))) { throw "LayerProof.exe not found next to install.ps1" }
$dst = Join-Path $env:LOCALAPPDATA 'Programs\LayerProof'
Get-Process LayerProof, layerproof-cli -ErrorAction SilentlyContinue | Stop-Process -Force -ErrorAction SilentlyContinue
Start-Sleep -Milliseconds 500
if (Test-Path $dst) { Remove-Item -Recurse -Force $dst }
Copy-Item -Recurse $src $dst
$exe = Join-Path $dst 'LayerProof.exe'
$ws = New-Object -ComObject WScript.Shell
foreach ($dir in @([Environment]::GetFolderPath('Programs'), [Environment]::GetFolderPath('Desktop'))) {
    $lnk = $ws.CreateShortcut((Join-Path $dir 'LayerProof.lnk'))
    $lnk.TargetPath = $exe
    $lnk.WorkingDirectory = $dst
    $lnk.Description = 'LayerProof - check a 3D print before you print it'
    $lnk.IconLocation = "$exe,0"
    $lnk.Save()
}
Write-Host "LayerProof installed to $dst"
# Slice watcher: checks every Bambu Studio slice, even when a project's preset has no hook.
# Starts with Windows (Startup folder shortcut) and now.
$startup = [Environment]::GetFolderPath('Startup')
$wl = $ws.CreateShortcut((Join-Path $startup 'LayerProof slice watcher.lnk'))
$wl.TargetPath = $exe
$wl.Arguments = 'watch'
$wl.WorkingDirectory = $dst
$wl.Description = 'LayerProof - check every Bambu Studio slice'
$wl.IconLocation = "$exe,0"
$wl.Save()
Start-Process -FilePath $exe -ArgumentList 'watch' -WorkingDirectory $dst
Write-Host "Slice watcher started (also starts when you sign in to Windows)."
# Bambu Studio: add a "- LayerProof" copy of each process preset (existing presets are not changed)
try { & (Join-Path $dst 'layerproof-cli.exe') bambu-setup --exe $exe } catch { Write-Host "Bambu Studio presets not added: $_" }
Write-Host "Slicer post-processing line (Bambu Studio / OrcaSlicer: Others > Post-processing scripts):"
Write-Host "`"$exe`" post --open;"
Write-Host "Command line: $(Join-Path $dst 'layerproof-cli.exe') --help"
