Option Explicit
' The maintenance link must follow the selected portable release. Running an
' older copy of --install-shortcuts would reactivate that copy for all links.
Dim files, root, marker, stream, relative, pattern, app, data, shell, q, command, preview
preview = WScript.Arguments.Named.Exists("preview")
If WScript.Arguments.Count > 0 And Not preview Then Fail "Unsupported shortcut argument."
Set files = CreateObject("Scripting.FileSystemObject")
root = files.GetParentFolderName(files.GetParentFolderName(WScript.ScriptFullName))
marker = root & "\release\active-runtime.txt"
data = root & "\data"
If Not files.FileExists(marker) Then Fail "Missing release\active-runtime.txt."
Set stream = files.OpenTextFile(marker, 1)
relative = Trim(Replace(Replace(stream.ReadAll, vbCr, ""), vbLf, ""))
stream.Close
Set pattern = New RegExp
pattern.IgnoreCase = True
pattern.Pattern = "^(local-runtime\\)?PersonalManagement-[0-9]+\.[0-9]+\.[0-9]+\\(app\\)?PersonalManagement\.exe$"
If Not pattern.Test(relative) Then Fail "Invalid release\active-runtime.txt."
app = root & "\release\" & relative
If Not files.FileExists(app) Then Fail "The selected application is missing."
If Not files.FileExists(files.GetParentFolderName(app) & "\PersonalManagementService.exe") Then Fail "The selected service is missing."
If Not files.FileExists(data & "\database.sqlite3") Then Fail "The original database is missing."
q = Chr(34)
command = q & app & q & " --install-shortcuts --data-dir " & q & data & q
If preview Then
    WScript.StdOut.WriteLine command
    WScript.Quit 0
End If
Set shell = CreateObject("WScript.Shell")
shell.CurrentDirectory = files.GetParentFolderName(app)
WScript.Quit shell.Run(command, 1, True)

Sub Fail(message)
    If Not preview Then MsgBox message & vbCrLf & "No shortcuts were changed.", vbExclamation, "Personal Management"
    WScript.Quit 2
End Sub
