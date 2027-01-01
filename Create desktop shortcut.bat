@echo off
rem Puts a "Live Subtitles" shortcut on your desktop that starts this copy of the program.
powershell -NoProfile -Command "$d = [Environment]::GetFolderPath('Desktop'); $s = (New-Object -ComObject WScript.Shell).CreateShortcut((Join-Path $d 'Live Subtitles.lnk')); $s.TargetPath = '%~dp0runtime\pythonw.exe'; $s.Arguments = '\"%~dp0app\live_subtitles.py\"'; $s.WorkingDirectory = '%~dp0'; $s.Description = 'Live subtitles for Teams and anything else you hear'; $s.Save()"
if errorlevel 1 (
  echo Could not create the shortcut.
) else (
  echo Done: "Live Subtitles" is now on your desktop.
)
pause
