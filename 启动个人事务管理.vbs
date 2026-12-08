Set shell = CreateObject("WScript.Shell")
Set fso = CreateObject("Scripting.FileSystemObject")
base = fso.GetParentFolderName(WScript.ScriptFullName)
active = base & "\release\local-runtime\PersonalManagement-1.3.9\app\PersonalManagement.exe"
pointer = base & "\release\active-runtime.txt"
If fso.FileExists(pointer) Then
    Set stream = fso.OpenTextFile(pointer, 1)
    selected = Trim(stream.ReadAll)
    stream.Close
    selected = Replace(Replace(selected, vbCr, ""), vbLf, "")
    Set rule = New RegExp
    rule.IgnoreCase = True
    rule.Pattern = "^(local-runtime\\)?PersonalManagement-[0-9]+\.[0-9]+\.[0-9]+\\(app\\)?PersonalManagement\.exe$"
    If Not rule.Test(selected) Then WScript.Quit 2
    active = base & "\release\" & selected
End If
If Not fso.FileExists(active) Then WScript.Quit 3
shell.Run Chr(34) & active & Chr(34) & " --data-dir " & Chr(34) & base & "\data" & Chr(34), 1, False
