' ============================================================================
' L.E.O. Production Launcher (Stage 3 cutover)
' ----------------------------------------------------------------------------
' Launches the integrated Tauri HUD shell, which owns backend startup:
'   - spawns pythonw leo_backend.py with LEO_TAURI_SHELL=1 (unless one is
'     already listening on port 5000, in which case it attaches)
'   - holds the child in a kill-on-close Job Object (no orphans)
'   - loads the Flask HUD once the backend port is ready
'
' Rollback: restore the previous launcher content (git checkout Launch_LEO.vbs
' or re-add the two WshShell lines) to launch the legacy pywebview app:
'   WshShell.CurrentDirectory = "C:\Users\HP\Desktop\Yaksh\LEO"
'   WshShell.Run "C:\Users\HP\anaconda3\pythonw.exe leo_backend.py", 0, False
' Before a legacy relaunch, ensure no Tauri-owned backend is still running
' (no leo-hud.exe / pythonw leo_backend.py process, port 5000 free).
' ============================================================================

Set fso = CreateObject("Scripting.FileSystemObject")
Set WshShell = CreateObject("WScript.Shell")

' Resolve the production LEO directory from THIS script's own location
leoDir = fso.GetParentFolderName(WScript.ScriptFullName)

' The integrated production Tauri executable (NOT the sibling leo-tauri-poc)
exePath = leoDir & "\leo-tauri\src-tauri\target\release\leo-hud.exe"

' Fail loudly with a useful message if the production build is missing
If Not fso.FileExists(exePath) Then
    MsgBox "L.E.O. production Tauri executable not found:" & vbCrLf & _
           exePath & vbCrLf & vbCrLf & _
           "Build it with:" & vbCrLf & _
           "  cd " & leoDir & "\leo-tauri\src-tauri" & vbCrLf & _
           "  cargo build --release --features custom-protocol", _
           vbCritical, "L.E.O. Launcher"
    WScript.Quit 1
End If

' Launch the Tauri shell: hidden (no console), non-blocking.
' Python is NOT started here - the shell owns backend startup.
WshShell.CurrentDirectory = leoDir
WshShell.Run """" & exePath & """", 0, False
