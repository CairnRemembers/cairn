Option Explicit
Dim shell, exe
Set shell = CreateObject("WScript.Shell")
If WScript.Arguments.Count <> 1 Then WScript.Quit 2
exe = WScript.Arguments(0)
If InStr(exe, Chr(34)) > 0 Or LCase(Right(exe, 11)) <> "\python.exe" Then WScript.Quit 2
shell.Run Chr(34) & exe & Chr(34) & " -X utf8 -B -m cairn.desktop_launcher", 0, False
