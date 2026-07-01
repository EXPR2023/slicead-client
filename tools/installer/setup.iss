; -- Slicead Inno Setup Script --
; 该脚本用于为 "Slicead" Python 应用程序创建一个 Windows 安装程序。
; 在运行此脚本之前，请确保已使用 PyInstaller 将您的应用程序打包到 'dist\Slicead' 目录中。

#define MyAppName "Slicead"
#ifndef MyAppVersion
#define MyAppVersion "0.3.1-alpha"
#endif
#define MyAppPublisher "EXPR2023"
#define MyAppURL "https://github.com/EXPR2023/slicead-client"
#define MyAppExeName "Slicead.exe"
#define MyAppId "{{F8A1B2C3-D4E5-F6A7-B8C9-D0E1F2A3B4C5}}"
#ifndef Variant
	#define Variant "A"
#endif
#define BuildVariant UpperCase(Variant)
#if BuildVariant != "A" && BuildVariant != "B" && BuildVariant != "C"
	#error "Invalid Variant. Expected A/B/C. Example: iscc /DVariant=A setup.iss"
#endif
#define MyOutputName "Slicead-" + MyAppVersion + "-" + BuildVariant
#define MyIconFile "slicead\assets\sliceadsc.ico"
; PyInstaller (onedir) 默认输出目录：dist\Slicead\
; Slicead.spec 中 COLLECT(name='Slicead') 会生成 dist\Slicead\...
#define MySourceDir "dist\Slicead-" + BuildVariant

[Setup]
; 注意: AppId 是一个唯一的 GUID。为每个新应用或重大版本更改生成一个新的。
; 您可以使用 Inno Setup IDE 中的 "Tools -> Generate GUID" 功能来生成。
AppId={#MyAppId}
AppName={#MyAppName}
AppVersion={#MyAppVersion}
AppPublisher={#MyAppPublisher}
AppPublisherURL={#MyAppURL}
AppSupportURL={#MyAppURL}
AppUpdatesURL={#MyAppURL}
DefaultDirName={autopf}\{#MyAppName}
DefaultGroupName={#MyAppName}
DisableProgramGroupPage=yes
; 显式开启“选择安装目录”页面（默认本来就是开启的，但这里写明以避免后续误改）
DisableDirPage=no
; 允许用户选择是否需要管理员权限安装：
; - 选“需要管理员”则可以写入 Program Files 等位置
; - 选“仅当前用户”则可安装到自选路径（受权限限制），更适合无管理员权限的机器
PrivilegesRequiredOverridesAllowed=dialog
; 目录已存在时给出提示（避免用户误选已有目录导致覆盖困惑）
DirExistsWarning=yes
; 记住用户上一次选择的安装目录，升级/重装更顺手
UsePreviousAppDir=yes
; 'OutputBaseFilename' 定义了生成的安装程序文件的名称。
OutputBaseFilename={#MyOutputName}
; 'SetupIconFile' 是安装程序本身显示的图标。
SetupIconFile={#MyIconFile}
LicenseFile=LICENSE
; 'UninstallDisplayIcon' 是在“控制面板”->“程序和功能”中显示的图标。
UninstallDisplayIcon={app}\{#MyAppExeName}
Compression=lzma
SolidCompression=yes
WizardStyle=modern
; 安装前尝试自动关闭正在运行的相关进程（标准 Inno Setup 行为）
CloseApplications=yes
CloseApplicationsFilter={#MyAppExeName}
RestartApplications=no

[Languages]
Name: "english"; MessagesFile: "compiler:Default.isl"
Name: "schinese"; MessagesFile: "compiler:Languages\ChineseSimplified.isl"

[Tasks]
Name: "desktopicon"; Description: "{cm:CreateDesktopIcon}"; GroupDescription: "{cm:AdditionalIcons}"; Flags: unchecked

[Files]
#if BuildVariant == "C"
Source: "{#MySourceDir}\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs; Excludes: "onnxruntime*;rapidocr_onnxruntime*"
#elif BuildVariant == "B"
Source: "{#MySourceDir}\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs; Excludes: "onnxruntime_providers_cuda.dll;onnxruntime_providers_tensorrt.dll"
#else
Source: "{#MySourceDir}\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs
#endif
Source: "..\..\LICENSE"; DestDir: "{app}"; Flags: ignoreversion
Source: "..\..\NOTICE"; DestDir: "{app}"; Flags: ignoreversion
Source: "..\..\docs\THIRD_PARTY_NOTICES.md"; DestDir: "{app}"; Flags: ignoreversion
Source: "..\..\licenses\*"; DestDir: "{app}\licenses"; Flags: ignoreversion recursesubdirs createallsubdirs
; Install the multi-size ICO separately so shell shortcuts can use the full-resolution
; icon directly instead of relying on Windows to extract/cache one from the EXE.
Source: "{#MyIconFile}"; DestDir: "{app}"; Flags: ignoreversion
; Optional CUDA libraries
; 注意：main.py 会把 {app}\libs_cuda 加入 DLL 搜索路径，因此这里必须安装到 libs_cuda 子目录
#if BuildVariant == "A"
Source: "libs_cuda\*.dll"; DestDir: "{app}\libs_cuda"; Flags: ignoreversion
#endif

[InstallDelete]
; 跨版安装残留清理：B/C 安装时移除旧 libs_cuda
#if BuildVariant == "B" || BuildVariant == "C"
Type: filesandordirs; Name: "{app}\libs_cuda"
#endif
; C 安装时移除 OCR/GPU 相关旧残留
#if BuildVariant == "C"
Type: filesandordirs; Name: "{app}\onnxruntime*"
Type: filesandordirs; Name: "{app}\rapidocr_onnxruntime*"
#endif
; B 安装时移除 GPU provider DLL 残留
#if BuildVariant == "B"
Type: files; Name: "{app}\onnxruntime_providers_cuda.dll"
Type: files; Name: "{app}\onnxruntime_providers_tensorrt.dll"
#endif

[Icons]
Name: "{autoprograms}\{#MyAppName}"; Filename: "{app}\{#MyAppExeName}"; WorkingDir: "{app}"; IconFilename: "{app}\sliceadsc.ico"; IconIndex: 0
Name: "{autodesktop}\{#MyAppName}"; Filename: "{app}\{#MyAppExeName}"; WorkingDir: "{app}"; IconFilename: "{app}\sliceadsc.ico"; IconIndex: 0; Tasks: desktopicon

[Run]
Filename: "{app}\{#MyAppExeName}"; WorkingDir: "{app}"; Description: "{cm:LaunchProgram,{#StringChange(MyAppName, '&', '&&')}}"; Flags: postinstall skipifsilent waituntilidle runasoriginaluser

[Code]
var
	SkipReadyOverwritePrompt: Boolean;

function IsSliceadUninstallEntry(const DisplayName: string; const Publisher: string): Boolean;
var
	NameLower: string;
	PublisherLower: string;
begin
	NameLower := Lowercase(Trim(DisplayName));
	PublisherLower := Lowercase(Trim(Publisher));
	Result := (Pos(Lowercase('{#MyAppName}'), NameLower) = 1) and ((PublisherLower = '') or (PublisherLower = Lowercase('{#MyAppPublisher}')));
end;

function TryFindInUninstallRoot(const RootKey: Integer; const RootPath: string; var UninstallString: string; var InstalledVersion: string; var InstalledLocation: string): Boolean;
var
	SubKeys: TArrayOfString;
	EntryPath: string;
	DisplayName: string;
	Publisher: string;
	CurrentUninstallString: string;
	I: Integer;
begin
	Result := False;
	if not RegGetSubkeyNames(RootKey, RootPath, SubKeys) then
	begin
		exit;
	end;

	for I := 0 to GetArrayLength(SubKeys) - 1 do
	begin
		EntryPath := RootPath + '\' + SubKeys[I];
		DisplayName := '';
		Publisher := '';
		CurrentUninstallString := '';

		RegQueryStringValue(RootKey, EntryPath, 'DisplayName', DisplayName);
		RegQueryStringValue(RootKey, EntryPath, 'Publisher', Publisher);

		if not IsSliceadUninstallEntry(DisplayName, Publisher) then
		begin
			continue;
		end;

		if not RegQueryStringValue(RootKey, EntryPath, 'UninstallString', CurrentUninstallString) then
		begin
			continue;
		end;

		UninstallString := CurrentUninstallString;
		InstalledVersion := '';
		InstalledLocation := '';
		RegQueryStringValue(RootKey, EntryPath, 'DisplayVersion', InstalledVersion);
		RegQueryStringValue(RootKey, EntryPath, 'InstallLocation', InstalledLocation);
		Result := True;
		exit;
	end;
end;

function GetUninstallInfo(var UninstallString: string; var InstalledVersion: string; var InstalledLocation: string): Boolean;
begin
	UninstallString := '';
	InstalledVersion := '';
	InstalledLocation := '';

	Result :=
		TryFindInUninstallRoot(HKCU, 'Software\Microsoft\Windows\CurrentVersion\Uninstall', UninstallString, InstalledVersion, InstalledLocation) or
		TryFindInUninstallRoot(HKLM, 'Software\Microsoft\Windows\CurrentVersion\Uninstall', UninstallString, InstalledVersion, InstalledLocation) or
		TryFindInUninstallRoot(HKLM32, 'Software\Microsoft\Windows\CurrentVersion\Uninstall', UninstallString, InstalledVersion, InstalledLocation) or
		TryFindInUninstallRoot(HKLM64, 'Software\Microsoft\Windows\CurrentVersion\Uninstall', UninstallString, InstalledVersion, InstalledLocation);
end;

function SplitCommandLine(const CommandLine: string; var FileName: string; var Params: string): Boolean;
var
	S: string;
	I: Integer;
begin
	Result := False;
	FileName := '';
	Params := '';
	S := Trim(CommandLine);
	if S = '' then
	begin
		exit;
	end;

	if S[1] = '"' then
	begin
		Delete(S, 1, 1);
		I := Pos('"', S);
		if I <= 0 then
		begin
			exit;
		end;
		FileName := Copy(S, 1, I - 1);
		Params := Trim(Copy(S, I + 1, MaxInt));
	end
	else
	begin
		I := Pos(' ', S);
		if I > 0 then
		begin
			FileName := Copy(S, 1, I - 1);
			Params := Trim(Copy(S, I + 1, MaxInt));
		end
		else
		begin
			FileName := S;
		end;
	end;

	Result := FileName <> '';
end;

function InitializeSetup: Boolean;
var
	UninstallString: string;
	InstalledVersion: string;
	InstalledLocation: string;
	UninstallExe: string;
	UninstallParams: string;
	ChoiceResult: Integer;
	ResultCode: Integer;
begin
	Result := True;
	SkipReadyOverwritePrompt := False;
	if not GetUninstallInfo(UninstallString, InstalledVersion, InstalledLocation) then
	begin
		exit;
	end;

	ChoiceResult := MsgBox(
		'检测到已安装的 Slicead。' + #13#10 +
		'版本：' + InstalledVersion + #13#10 +
		'路径：' + InstalledLocation + #13#10#13#10 +
		'是：先卸载旧版本，再安装新版本（推荐）' + #13#10 +
		'否：直接覆盖安装' + #13#10 +
		'取消：退出安装',
		mbConfirmation,
		MB_YESNOCANCEL
	);

	if ChoiceResult = IDCANCEL then
	begin
		Result := False;
		exit;
	end;

	SkipReadyOverwritePrompt := True;

	if ChoiceResult = IDYES then
	begin
		if not SplitCommandLine(UninstallString, UninstallExe, UninstallParams) then
		begin
			MsgBox('无法解析旧版本卸载命令，请先手动卸载后重试。', mbError, MB_OK);
			Result := False;
			exit;
		end;

		UninstallParams := Trim(UninstallParams + ' /VERYSILENT /SUPPRESSMSGBOXES /NORESTART "_?=' + ExtractFileDir(UninstallExe) + '"');

		if not Exec(UninstallExe, UninstallParams, '', SW_HIDE, ewWaitUntilTerminated, ResultCode) then
		begin
			MsgBox('无法启动旧版本卸载程序，请先手动卸载后重试。', mbError, MB_OK);
			Result := False;
			exit;
		end;

		if ResultCode <> 0 then
		begin
			MsgBox('旧版本卸载未成功完成，请先手动卸载后重试。', mbError, MB_OK);
			Result := False;
			exit;
		end;
	end;
end;

function NextButtonClick(CurPageID: Integer): Boolean;
var
	ExistingExe: string;
	ConfirmResult: Integer;
begin
	Result := True;
	if SkipReadyOverwritePrompt then
	begin
		exit;
	end;

	// 在“准备安装”点击下一步时，若目标目录已有旧程序，要求用户明确确认是否继续覆盖升级
	if CurPageID = wpReady then
	begin
		ExistingExe := ExpandConstant('{app}\{#MyAppExeName}');
		if FileExists(ExistingExe) then
		begin
			ConfirmResult := MsgBox(
				'检测到目标目录中已存在 Slicead。' + #13#10#13#10 +
				'安装目录：' + ExpandConstant('{app}') + #13#10 +
				'将继续执行覆盖升级安装。是否继续？',
				mbConfirmation,
				MB_YESNO
			);
			if ConfirmResult = IDNO then
			begin
				Result := False;
			end;
		end;
	end;
end;
