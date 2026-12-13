; Inno Setup 6 script: turns one package folder from tools/make_package.py into a Setup .exe
;   ISCC /DEdition=event /DSrc=C:\path\dist\RNF-Event installer\rnf.iss
; build_windows.bat does this for all three when Inno Setup 6 is installed.
; UNVERIFIED: written without a Windows machine; test the Setup .exe on a clean PC before selling it.
#ifndef Edition
  #define Edition "friendship"
#endif
#ifndef Src
  #define Src "..\dist\RNF-Friendship"
#endif
#if Edition == "event"
  #define Title "RNF Event Photo Booth"
#elif Edition == "both"
  #define Title "RNF Photo Booth"
#else
  #define Title "RNF Friendship Receipt Booth"
#endif

[Setup]
AppId={{B7E3C4A1-5F0D-4E52-9A63-RNF{#Edition}}
AppName={#Title}
AppVersion=1.0
DefaultDirName={localappdata}\RNF-{#Edition}
DefaultGroupName={#Title}
PrivilegesRequired=lowest
OutputDir=..\dist
OutputBaseFilename=RNF-{#Edition}-Setup
Compression=lzma2
SolidCompression=yes
DisableProgramGroupPage=yes
UninstallDisplayName={#Title}

[Files]
Source: "{#Src}\*"; DestDir: "{app}"; Flags: recursesubdirs createallsubdirs ignoreversion

[Icons]
Name: "{autodesktop}\{#Title}"; Filename: "{app}\run_windows.bat"; WorkingDir: "{app}"
Name: "{group}\{#Title}"; Filename: "{app}\run_windows.bat"; WorkingDir: "{app}"

[Run]
; prepares Python packages (needs Python 3 and internet once) and allows the share port in Windows Firewall
; (Install_RNF.bat asks Windows once with a Yes/No prompt); the shortcuts above are made by this installer
Filename: "{app}\Install_RNF.bat"; Parameters: "noshortcut"; Description: "Prepare the booth now (needs internet)"; Flags: postinstall shellexec waituntilterminated

[UninstallRun]
; removes the booth's Windows Firewall rule (share port for phones); Windows asks Yes/No first
Filename: "powershell.exe"; Parameters: "-NoProfile -ExecutionPolicy Bypass -WindowStyle Hidden -File ""{app}\app\win_firewall.ps1"" -Remove"; Flags: shellexec runhidden waituntilterminated; Verb: "runas"; RunOnceId: "RNFFirewallRule"

[UninstallDelete]
Type: filesandordirs; Name: "{app}\.venv-win"
