# Removes LayerProof for the current user. Your reports in "LayerProof Reports" stay.
$dst = Join-Path $env:LOCALAPPDATA 'Programs\LayerProof'
Get-Process LayerProof, layerproof-cli -ErrorAction SilentlyContinue | Stop-Process -Force -ErrorAction SilentlyContinue
Start-Sleep -Milliseconds 500
if (Test-Path $dst) { Remove-Item -Recurse -Force $dst }
foreach ($dir in @([Environment]::GetFolderPath('Programs'), [Environment]::GetFolderPath('Desktop'))) {
    $l = Join-Path $dir 'LayerProof.lnk'; if (Test-Path $l) { Remove-Item $l }
}
$l = Join-Path ([Environment]::GetFolderPath('Startup')) 'LayerProof slice watcher.lnk'; if (Test-Path $l) { Remove-Item $l }
Write-Host "LayerProof removed."
