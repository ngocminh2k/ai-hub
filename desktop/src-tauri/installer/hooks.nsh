; What Tauri's NSIS installer does besides: the app and its hub are stopped first, and leaving takes back what the app
; has changed in Windows (src/leave.rs). Tauri's own part removes the files, the shortcuts and the autostart entry.

!macro NSIS_HOOK_PREINSTALL
  ${If} ${FileExists} "$INSTDIR\${MAINBINARYNAME}.exe"
    ExecWait '"$INSTDIR\${MAINBINARYNAME}.exe" --stop'
  ${EndIf}
!macroend

!macro NSIS_HOOK_PREUNINSTALL
  ; Run by the installer of another version: it does not say /UPDATE, but starts this file where it is. By itself an
  ; uninstaller runs from a copy in the temporary folder.
  ${If} $UpdateMode <> 1
  ${AndIf} $EXEDIR == $INSTDIR
    MessageBox MB_YESNO|MB_ICONQUESTION "Bạn đang cài bản khác của AI Hub?$\r$\n$\r$\nChọn Yes để giữ quyền cho máy khác vào hub và mục tự chạy. Chọn No để gỡ hẳn." /SD IDYES IDNO +2
    StrCpy $UpdateMode 1
  ${EndIf}
  ${If} $UpdateMode = 1
    ExecWait '"$INSTDIR\${MAINBINARYNAME}.exe" --stop'
  ${ElseIf} ${Silent}
    ExecWait '"$INSTDIR\${MAINBINARYNAME}.exe" --uninstall --silent'
  ${Else}
    ExecWait '"$INSTDIR\${MAINBINARYNAME}.exe" --uninstall'
  ${EndIf}
!macroend
