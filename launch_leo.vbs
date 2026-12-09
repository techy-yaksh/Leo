' ==============================================================================
' launch_leo.vbs - L.E.O. Mothership silent launcher
' ==============================================================================
' Behaviour:
'   1. L.E.O. already active (backend answering on 127.0.0.1:5000)?
'        -> POST /api/control/fleet {"action":"open_control_panel"} to open or
'           focus the Mothership Control Panel, then exit immediately.
'           No duplicate pill, no port-5000 collision.
'   2. Shell (leo-hud.exe) alive but backend gone?
'        -> the shell is mid-shutdown / will self-exit; do nothing.
'   3. Cold start:
'        -> run target\release\leo-hud.exe (falls back to target\debug, then to
'           a headless pythonw leo_backend.py). The shell spawns the Python
'           backend as a kill-on-close Job Object child.
' Everything runs windowless: WshShell.Run ..., 0, False.
' ==============================================================================

Option Explicit

Const SHELL_EXE_RELEASE = "C:\Users\HP\Desktop\Yaksh\LEO\leo-tauri\src-tauri\target\release\leo-hud.exe"
Const SHELL_EXE_DEBUG = "C:\Users\HP\Desktop\Yaksh\LEO\leo-tauri\src-tauri\target\debug\leo-hud.exe"
Const FLEET_URL = "http://127.0.0.1:5000/api/control/fleet"

Dim shell, fso, scriptDir
Set shell = CreateObject("WScript.Shell")
Set fso = CreateObject("Scripting.FileSystemObject")
scriptDir = fso.GetParentFolderName(WScript.ScriptFullName)

' --- 1. Already active? Focus the Control Panel and exit immediately. -------
If PostJson(FLEET_URL, "{""action"":""open_control_panel""}") = 200 Then
    WScript.Quit 0
End If

' --- 2. Shell alive without backend? It is shutting itself down; wait it out.
If ShellRunning() Then
    WScript.Quit 0
End If

' --- 3. Cold start (windowless). ---------------------------------------------
If fso.FileExists(SHELL_EXE_RELEASE) Then
    shell.Run """" & SHELL_EXE_RELEASE & """", 0, False
ElseIf fso.FileExists(SHELL_EXE_DEBUG) Then
    shell.Run """" & SHELL_EXE_DEBUG & """", 0, False
Else
    ' No compiled shell on disk: start the backend headless (services only).
    shell.Run "pythonw.exe """ & scriptDir & "\leo_backend.py""", 0, False
End If

WScript.Quit 0


' ------------------------------------------------------------------------------
' POST one JSON payload; returns the HTTP status code, or 0 on any error
' (connection refused / timeout => backend not running).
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
' True when a leo-hud.exe process is currently running (WMI query).
' ------------------------------------------------------------------------------
Function ShellRunning()
    Dim wmi, procs, p
    ShellRunning = False
    On Error Resume Next
    Set wmi = GetObject("winmgmts:\\.\root\cimv2")
    Set procs = wmi.ExecQuery("SELECT Name FROM Win32_Process WHERE Name = 'leo-hud.exe'")
    If Err.Number <> 0 Then
        Err.Clear
        On Error GoTo 0
        Exit Function
    End If
    For Each p In procs
        ShellRunning = True
        Exit For
    Next
    On Error GoTo 0
End Function
