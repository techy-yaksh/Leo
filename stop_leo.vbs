' ==============================================================================
' stop_leo.vbs - L.E.O. Mothership silent shutdown
' ==============================================================================
' Behaviour:
'   1. Graceful: POST /process_command {"command":"power down"} - the existing
'      designed exit path (audio goodbye, hud_exit event, clean os._exit). The
'      Tauri shell receives hud_exit over /hud_events and exits; RunEvent::Exit
'      closes the kill-on-close Job Object, which terminates the spawned
'      Python backend child.
'   2. Sweep: after a short grace period, WMI-terminate any surviving
'      leo-hud.exe (hard kill still closes the Job Object -> child dies) and
'      any pythonw.exe whose command line is leo_backend.py (headless backend).
'      Other pythonw processes are left untouched.
' Everything runs windowless; no confirmation dialogs.
' ==============================================================================

Option Explicit

Const CMD_URL = "http://127.0.0.1:5000/process_command"
Const GRACE_MS = 2500

Dim shell, fso
Set shell = CreateObject("WScript.Shell")
Set fso = CreateObject("Scripting.FileSystemObject")

' --- 1. Graceful exit via the backend's own power-down intent. ---------------
PostJson CMD_URL, "{""command"":""power down""}"

' --- 2. Sweep survivors (no-ops when nothing is left). -----------------------
WScript.Sleep GRACE_MS
KillProcess "leo-hud.exe", ""                 ' shell; Job Object kills its child
KillProcess "pythonw.exe", "leo_backend.py"   ' headless backend only

WScript.Quit 0


' ------------------------------------------------------------------------------
' POST one JSON payload; returns the HTTP status code, or 0 on any error.
' ------------------------------------------------------------------------------
Function PostJson(url, body)
    Dim http
    PostJson = 0
    On Error Resume Next
    Set http = CreateObject("MSXML2.ServerXMLHTTP.6.0")
    If Err.Number <> 0 Then
        Err.Clear
        On Error GoTo 0
        Exit Function
    End If
    http.setTimeouts 800, 800, 1200, 1200
    http.Open "POST", url, False
    http.setRequestHeader "Content-Type", "application/json"
    http.send body
    If Err.Number = 0 Then
        PostJson = http.status
    Else
        Err.Clear
        PostJson = 0
    End If
    Set http = Nothing
    On Error GoTo 0
End Function


' ------------------------------------------------------------------------------
' Terminate every process named exeName whose command line contains
' cmdlineHint (empty hint = match all). Never raises.
' ------------------------------------------------------------------------------
Sub KillProcess(exeName, cmdlineHint)
    Dim wmi, procs, p, query
    On Error Resume Next
    Set wmi = GetObject("winmgmts:\\.\root\cimv2")
    If Err.Number <> 0 Then
        Err.Clear
        On Error GoTo 0
        Exit Sub
    End If
    query = "SELECT ProcessId, CommandLine FROM Win32_Process WHERE Name = '" & exeName & "'"
    Set procs = wmi.ExecQuery(query)
    If Err.Number <> 0 Then
        Err.Clear
        On Error GoTo 0
        Exit Sub
    End If
    For Each p In procs
        If cmdlineHint = "" Or InStr(p.CommandLine & "", cmdlineHint) > 0 Then
            p.Terminate
        End If
    Next
    On Error GoTo 0
End Sub
