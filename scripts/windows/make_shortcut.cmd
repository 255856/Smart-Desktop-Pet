@echo off
setlocal
for %%I in ("%~dp0..\..") do set "PET_PROJECT_ROOT=%%~fI"
powershell -NoProfile -ExecutionPolicy Bypass -Command ^
  "$root=$env:PET_PROJECT_ROOT; $desktop=[Environment]::GetFolderPath('Desktop');" ^
  "$ws=New-Object -ComObject WScript.Shell;" ^
  "$link=$ws.CreateShortcut((Join-Path $desktop 'DesktopPet.lnk'));" ^
  "$link.TargetPath=Join-Path $root 'scripts\windows\start_silent.vbs';" ^
  "$link.WorkingDirectory=$root; $link.WindowStyle=7;" ^
  "$link.Description='Desktop Pet';" ^
  "$link.IconLocation=(Join-Path $root 'assets\icon.ico')+',0';" ^
  "$link.Save(); Write-Host ('Saved: '+$link.FullName)"
endlocal
