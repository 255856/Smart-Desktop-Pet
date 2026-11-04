Set WshShell = CreateObject("WScript.Shell")
Set FSO = CreateObject("Scripting.FileSystemObject")
scriptDir = FSO.GetParentFolderName(WScript.ScriptFullName)
WshShell.CurrentDirectory = scriptDir
pythonExe = FSO.BuildPath(scriptDir, ".venv\Scripts\pythonw.exe")
If Not FSO.FileExists(pythonExe) Then pythonExe = "pythonw.exe"
WshShell.Run Chr(34) & pythonExe & Chr(34) & " " & Chr(34) & FSO.BuildPath(scriptDir, "main.py") & Chr(34), 0, False
