; Instalador do Windows (Inno Setup 6): iscc /DAppVersion=0.1.0 packaging\polinvest.iss
; Instala na pasta do usuário (sem administrador). A base de dados fica em
; %LOCALAPPDATA%\polinvest e não é apagada ao desinstalar.
#ifndef AppVersion
  #define AppVersion "0.0.0"
#endif

[Setup]
AppId={{8C4F7A52-3B1E-4C59-9C1A-7E2D6F0B9A31}
AppName=Polinvest
AppVersion={#AppVersion}
AppPublisher=Projeto Polinvest (código aberto, AGPL-3.0)
AppPublisherURL=https://github.com/rebpoli/polinvest
DefaultDirName={localappdata}\Programs\Polinvest
DefaultGroupName=Polinvest
DisableProgramGroupPage=yes
PrivilegesRequired=lowest
OutputDir=..\dist
OutputBaseFilename=Polinvest-{#AppVersion}-windows-setup
Compression=lzma2/max
SolidCompression=yes
WizardStyle=modern
LicenseFile=..\LICENSE
UninstallDisplayIcon={app}\Polinvest.exe
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible

[Languages]
Name: "brazilianportuguese"; MessagesFile: "compiler:Languages\BrazilianPortuguese.isl"

[Tasks]
Name: "desktopicon"; Description: "Criar atalho na área de trabalho"; Flags: unchecked

[Files]
Source: "..\dist\Polinvest\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{group}\Polinvest"; Filename: "{app}\Polinvest.exe"
Name: "{group}\Desinstalar o Polinvest"; Filename: "{uninstallexe}"
Name: "{userdesktop}\Polinvest"; Filename: "{app}\Polinvest.exe"; Tasks: desktopicon

[Run]
Filename: "{app}\Polinvest.exe"; Description: "Abrir o Polinvest"; Flags: nowait postinstall skipifsilent
