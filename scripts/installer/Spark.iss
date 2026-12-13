#ifndef AppDir
  #error AppDir must be supplied
#endif
#ifndef AppVersion
  #error AppVersion must be supplied
#endif
#ifndef IconFile
  #error IconFile must be supplied
#endif
#ifndef InstallerOutput
  #error InstallerOutput must be supplied
#endif

[Setup]
AppId={{8E3C6C2F-9F1A-4D7E-A8C1-4A9F2D7B1E65}
AppName={cm:AppDisplayName}
AppVersion={#AppVersion}
AppVerName={cm:AppDisplayName} {#AppVersion}
VersionInfoProductName=续火花
VersionInfoDescription=续火花 / Spark Setup
DefaultDirName={localappdata}\Programs\Spark
DefaultGroupName={cm:AppDisplayName}
PrivilegesRequired=lowest
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
OutputDir={#InstallerOutput}
OutputBaseFilename=Spark-Setup
SetupIconFile={#IconFile}
UninstallDisplayIcon={app}\Spark.exe
UninstallDisplayName={cm:AppDisplayName}
Compression=lzma2/ultra64
SolidCompression=yes
WizardStyle=modern
DisableProgramGroupPage=yes
CloseApplications=yes
RestartApplications=no
ShowLanguageDialog=no
LanguageDetectionMethod=uilanguage

[Languages]
Name: "en"; MessagesFile: "compiler:Default.isl"
Name: "zh_CN"; MessagesFile: "ChineseSimplified.isl"

[CustomMessages]
en.AppDisplayName=Spark
zh_CN.AppDisplayName=续火花
en.LaunchApp=Launch Spark
zh_CN.LaunchApp=立即启动续火花

[Messages]
en.WelcomeLabel2=This will install [name/ver] on your computer.%n%nThis installer contains no account or login data. A desktop shortcut will be created automatically.
zh_CN.WelcomeLabel2=即将把 [name/ver] 安装到你的电脑。%n%n本安装包不包含任何账号或登录信息，安装完成后将自动在桌面创建快捷方式。

[Files]
Source: "{#AppDir}\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{userprograms}\{cm:AppDisplayName}"; Filename: "{app}\Spark.exe"; WorkingDir: "{app}"; IconFilename: "{app}\Spark.exe"
Name: "{userdesktop}\{cm:AppDisplayName}"; Filename: "{app}\Spark.exe"; WorkingDir: "{app}"; IconFilename: "{app}\Spark.exe"

[Run]
Filename: "{app}\Spark.exe"; Description: "{cm:LaunchApp}"; Flags: nowait postinstall skipifsilent