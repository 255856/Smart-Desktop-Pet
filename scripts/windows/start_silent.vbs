Set WshShell = CreateObject("WScript.Shell")
Set FSO = CreateObject("Scripting.FileSystemObject")
scriptDir = FSO.GetParentFolderName(WScript.ScriptFullName)
projectDir = FSO.GetParentFolderName(FSO.GetParentFolderName(scriptDir))
WshShell.CurrentDirectory = projectDir
pythonExe = FSO.BuildPath(projectDir, ".venv\Scripts\pythonw.exe")
If Not FSO.FileExists(pythonExe) Then pythonExe = "pythonw.exe"
WshShell.Run Chr(34) & pythonExe & Chr(34) & " " & Chr(34) & FSO.BuildPath(projectDir, "main.py") & Chr(34), 0, False
