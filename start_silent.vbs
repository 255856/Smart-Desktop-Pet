' Keep existing desktop shortcuts working after the Windows launchers moved.
Set shell = CreateObject("WScript.Shell")
Set files = CreateObject("Scripting.FileSystemObject")
root = files.GetParentFolderName(WScript.ScriptFullName)
launcher = files.BuildPath(root, "scripts\windows\start_silent.vbs")
shell.Run "wscript.exe " & Chr(34) & launcher & Chr(34), 0, False
