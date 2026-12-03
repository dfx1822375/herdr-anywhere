Set fso = CreateObject("Scripting.FileSystemObject")
Set shell = CreateObject("WScript.Shell")
dir = fso.GetParentFolderName(WScript.ScriptFullName)
ps = dir & "\focus-alert.ps1"

uri = ""
If WScript.Arguments.Count > 0 Then
  Set re = New RegExp
  re.Pattern = "[^A-Za-z0-9:/?=&%._+-]"
  re.Global = True
  uri = re.Replace(WScript.Arguments(0), "")
End If

cmd = "powershell.exe -NoProfile -NonInteractive -WindowStyle Hidden -ExecutionPolicy Bypass -File """ & ps & """ -Uri """ & uri & """"
shell.Run cmd, 0, False
