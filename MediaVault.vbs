' MediaVault Desktop Application - Silent Windows Launcher
Set objFSO = CreateObject("Scripting.FileSystemObject")
Set objShell = CreateObject("WScript.Shell")

scriptDir = objFSO.GetParentFolderName(WScript.ScriptFullName)
pythonwPath = scriptDir & "\backend\.venv\Scripts\pythonw.exe"
desktopAppPath = scriptDir & "\scripts\desktop_app.py"

If Not objFSO.FileExists(pythonwPath) Then
    MsgBox "MediaVault virtual environment not found at: " & vbCrLf & pythonwPath, vbCritical, "MediaVault Error"
    WScript.Quit 1
End If

If Not objFSO.FileExists(desktopAppPath) Then
    MsgBox "MediaVault desktop app script not found at: " & vbCrLf & desktopAppPath, vbCritical, "MediaVault Error"
    WScript.Quit 1
End If

command = """" & pythonwPath & """ """ & desktopAppPath & """"
objShell.CurrentDirectory = scriptDir
' 0 = Hide window (completely silent launch, no terminal flash)
objShell.Run command, 0, False
