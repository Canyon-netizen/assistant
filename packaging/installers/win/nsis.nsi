; installer/packaging/win/nsis.nsi — NSIS 安装脚本（E-014）
!include "MUI2.nsh"

Name "Research Assistant"
OutFile "Research Assistant-1.0.0-setup.exe"
InstallDir "$PROGRAMFILES\Research Assistant"
RequestExecutionLevel user

!insertmacro MUI_PAGE_DIRECTORY
!insertmacro MUI_PAGE_INSTFILES
!insertmacro MUI_LANGUAGE "English"

Section "MainSection" SEC01
  SetOutPath "$INSTDIR"
  File /r "dist\*"

  WriteRegStr HKCU "Software\Microsoft\Windows\CurrentVersion\Run" "ResearchAssistant" '"$INSTDIR\research-assistant.exe"'

  CreateDirectory "$SMPROGRAMS\Research Assistant"
  CreateShortcut "$SMPROGRAMS\Research Assistant\Research Assistant.lnk" "$INSTDIR\research-assistant.exe"
SectionEnd

Section "Uninstall"
  DeleteRegKey HKCU "Software\Microsoft\Windows\CurrentVersion\Run"
  RMDir /r "$SMPROGRAMS\Research Assistant"
  RMDir /r "$INSTDIR"
SectionEnd