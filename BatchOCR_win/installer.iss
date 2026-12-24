; ===========================================================================
;  BatchOCR — Inno Setup script
;  Instalare aplicație + (opțional) Tesseract OCR + limbi selectabile + PATH
; ===========================================================================

#define MyAppName          "BatchOCR"
#ifndef MyAppVersion
#define MyAppVersion       "4.0.0"
#endif
#ifndef DistDir
#define DistDir             "dist"
#endif
#define TesseractVersion   "5.4.0.20240606"
#define TesseractSetupURL  "https://github.com/UB-Mannheim/tesseract/releases/download/v5.4.0.20240606/tesseract-ocr-w64-setup-5.4.0.20240606.exe"
#define TesseractSetupSHA256 "C885FFF6998E0608BA4BB8AB51436E1C6775C2BAFC2559A19B423E18678B60C9"
; Official PyTorch cp313 Windows x64 wheel indexes, pinned for this CPU bundle.
#define CudaTorchFile "torch-2.11.0+cu128-cp313-cp313-win_amd64.whl"
#define CudaTorchURL "https://download-r2.pytorch.org/whl/cu128/torch-2.11.0%2Bcu128-cp313-cp313-win_amd64.whl"
#define CudaTorchSHA256 "6f367e62fd81b75cdf23ca4b75ced834d2db2cf98d1588ac935bde345de9de23"
#define CudaTorchVisionFile "torchvision-0.26.0+cu128-cp313-cp313-win_amd64.whl"
#define CudaTorchVisionURL "https://download-r2.pytorch.org/whl/cu128/torchvision-0.26.0%2Bcu128-cp313-cp313-win_amd64.whl"
#define CudaTorchVisionSHA256 "0232cb219927a52d6c98ff202f32d1cdf4802c2195a85fc1f1a0c1b0b4983a4d"
#define TesseractRonURL    "https://github.com/tesseract-ocr/tessdata_fast/raw/main/ron.traineddata"
#define TesseractEngURL    "https://github.com/tesseract-ocr/tessdata_fast/raw/main/eng.traineddata"
#define TesseractFraURL    "https://github.com/tesseract-ocr/tessdata_fast/raw/main/fra.traineddata"
#define TesseractDeuURL    "https://github.com/tesseract-ocr/tessdata_fast/raw/main/deu.traineddata"
#define TesseractSpaURL    "https://github.com/tesseract-ocr/tessdata_fast/raw/main/spa.traineddata"
#define TesseractItaURL    "https://github.com/tesseract-ocr/tessdata_fast/raw/main/ita.traineddata"
#define TesseractHunURL    "https://github.com/tesseract-ocr/tessdata_fast/raw/main/hun.traineddata"
#define TesseractPorURL    "https://github.com/tesseract-ocr/tessdata_fast/raw/main/por.traineddata"
#define TesseractNldURL    "https://github.com/tesseract-ocr/tessdata_fast/raw/main/nld.traineddata"
#define TesseractPolURL    "https://github.com/tesseract-ocr/tessdata_fast/raw/main/pol.traineddata"
#define TesseractCesURL    "https://github.com/tesseract-ocr/tessdata_fast/raw/main/ces.traineddata"
#define TesseractSlkURL    "https://github.com/tesseract-ocr/tessdata_fast/raw/main/slk.traineddata"
#define TesseractUkrURL    "https://github.com/tesseract-ocr/tessdata_fast/raw/main/ukr.traineddata"
#define TesseractRusURL    "https://github.com/tesseract-ocr/tessdata_fast/raw/main/rus.traineddata"
#define TesseractTurURL    "https://github.com/tesseract-ocr/tessdata_fast/raw/main/tur.traineddata"
#define TesseractBulURL    "https://github.com/tesseract-ocr/tessdata_fast/raw/main/bul.traineddata"
#define TesseractHrvURL    "https://github.com/tesseract-ocr/tessdata_fast/raw/main/hrv.traineddata"
#define TesseractSrpURL    "https://github.com/tesseract-ocr/tessdata_fast/raw/main/srp.traineddata"
#define TesseractEllURL    "https://github.com/tesseract-ocr/tessdata_fast/raw/main/ell.traineddata"
#define TesseractLatURL    "https://github.com/tesseract-ocr/tessdata_fast/raw/main/lat.traineddata"

[Setup]
AppId=eu.paperio.batchocr
AppName=BatchOCR
AppVersion={#MyAppVersion}
AppPublisher=BatchOCR
DefaultDirName={autopf}\BatchOCR
DefaultGroupName={#MyAppName}
UninstallDisplayIcon={app}\BatchOCR.exe
OutputDir=installer_output
OutputBaseFilename=BatchOCR_{#MyAppVersion}_Setup
Compression=lzma2
SolidCompression=yes
SetupIconFile=app_icon.ico
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
WizardStyle=modern
ChangesEnvironment=yes
PrivilegesRequired=admin
SetupLogging=yes

[InstallDelete]
; Replace only managed Torch trees on upgrade, including obsolete CUDA DLLs.
; The optional overlay and model caches are outside these CPU bundle paths.
Type: filesandordirs; Name: "{app}\_internal\torch"
Type: filesandordirs; Name: "{app}\_internal\torchvision"
Type: filesandordirs; Name: "{app}\_internal\torch-*.dist-info"
Type: filesandordirs; Name: "{app}\_internal\torchvision-*.dist-info"

[Files]
Source: "{#DistDir}\BatchOCR\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{group}\BatchOCR"; Filename: "{app}\BatchOCR.exe"
Name: "{autodesktop}\BatchOCR"; Filename: "{app}\BatchOCR.exe"; Tasks: desktopicon

[UninstallDelete]
; Only the application-private optional runtime; user model caches are separate.
Type: filesandordirs; Name: "{app}\gpu_runtime"

[Tasks]
Name: "desktopicon";       Description: "Creează o scurtătură pe Desktop"; GroupDescription: "Scurtături:"
Name: "installtesseract";  Description: "Instalează Tesseract OCR {#TesseractVersion} (motor clasic, rapid)"; GroupDescription: "Dependințe Tesseract:"; Check: TesseractNeedsInstall
Name: "addtopath";         Description: "Adaugă Tesseract OCR în PATH (variabila de sistem)"; GroupDescription: "Dependințe Tesseract:"
Name: "installlangron";    Description: "Română (ron)"; GroupDescription: "Limbi Tesseract OCR de instalat:"
Name: "installlangeng";    Description: "Engleză (eng)"; GroupDescription: "Limbi Tesseract OCR de instalat:"
Name: "installlangfra";    Description: "Franceză (fra)"; GroupDescription: "Limbi Tesseract OCR de instalat:"; Flags: unchecked
Name: "installlangdeu";    Description: "Germană (deu)"; GroupDescription: "Limbi Tesseract OCR de instalat:"; Flags: unchecked
Name: "installlangspa";    Description: "Spaniolă (spa)"; GroupDescription: "Limbi Tesseract OCR de instalat:"; Flags: unchecked
Name: "installlangita";    Description: "Italiană (ita)"; GroupDescription: "Limbi Tesseract OCR de instalat:"; Flags: unchecked
Name: "installlanghun";    Description: "Maghiară (hun)"; GroupDescription: "Limbi Tesseract OCR de instalat:"; Flags: unchecked
Name: "installlangpor";    Description: "Portugheză (por)"; GroupDescription: "Limbi Tesseract OCR de instalat:"; Flags: unchecked
Name: "installlangnld";    Description: "Olandeză (nld)"; GroupDescription: "Limbi Tesseract OCR de instalat:"; Flags: unchecked
Name: "installlangpol";    Description: "Poloneză (pol)"; GroupDescription: "Limbi Tesseract OCR de instalat:"; Flags: unchecked
Name: "installlangces";    Description: "Cehă (ces)"; GroupDescription: "Limbi Tesseract OCR de instalat:"; Flags: unchecked
Name: "installlangslk";    Description: "Slovacă (slk)"; GroupDescription: "Limbi Tesseract OCR de instalat:"; Flags: unchecked
Name: "installlangukr";    Description: "Ucraineană (ukr)"; GroupDescription: "Limbi Tesseract OCR de instalat:"; Flags: unchecked
Name: "installlangrus";    Description: "Rusă (rus)"; GroupDescription: "Limbi Tesseract OCR de instalat:"; Flags: unchecked
Name: "installlangtur";    Description: "Turcă (tur)"; GroupDescription: "Limbi Tesseract OCR de instalat:"; Flags: unchecked
Name: "installlangbul";    Description: "Bulgară (bul)"; GroupDescription: "Limbi Tesseract OCR de instalat:"; Flags: unchecked
Name: "installlanghrv";    Description: "Croată (hrv)"; GroupDescription: "Limbi Tesseract OCR de instalat:"; Flags: unchecked
Name: "installlangsrp";    Description: "Sârbă (srp)"; GroupDescription: "Limbi Tesseract OCR de instalat:"; Flags: unchecked
Name: "installlangell";    Description: "Greacă (ell)"; GroupDescription: "Limbi Tesseract OCR de instalat:"; Flags: unchecked
Name: "installlanglat";    Description: "Latină (lat)"; GroupDescription: "Limbi Tesseract OCR de instalat:"; Flags: unchecked
Name: "downloaddocling";   Description: "Pre-descarcă modelele Docling (~300MB)"; GroupDescription: "Modele OCR (opțional):"; Flags: unchecked
Name: "installcuda"; Description: "Descarcă NVIDIA CUDA pentru Docling și NER (~2,8 GB)"; GroupDescription: "Accelerare GPU (opțional; necesită driver NVIDIA compatibil):"; Flags: unchecked

[Run]
Filename: "{app}\BatchOCR-cli.exe"; Parameters: "--download-models docling"; StatusMsg: "Se descarcă modelele Docling..."; Tasks: downloaddocling; Flags: waituntilterminated runhidden runasoriginaluser
Filename: "{app}\BatchOCR.exe"; Description: "Lansează BatchOCR"; Flags: nowait postinstall skipifsilent

; ===========================================================================
;  Cod Pascal: detecție Tesseract, descărcare, instalare, PATH, copiere modele
; ===========================================================================

[Code]
var
  DownloadPage: TDownloadWizardPage;
  DependenciesReady: Boolean;
  CudaDependenciesReady: Boolean;

// ---- Detecție directorul în care e (sau va fi) instalat Tesseract ----------

function TesseractInstallDir(): string;
begin
  if FileExists(ExpandConstant('{autopf}\Tesseract-OCR\tesseract.exe')) then
    Result := ExpandConstant('{autopf}\Tesseract-OCR')
  else if FileExists(ExpandConstant('{commonpf32}\Tesseract-OCR\tesseract.exe')) then
    Result := ExpandConstant('{commonpf32}\Tesseract-OCR')
  else if FileExists(ExpandConstant('{localappdata}\Programs\Tesseract-OCR\tesseract.exe')) then
    Result := ExpandConstant('{localappdata}\Programs\Tesseract-OCR')
  else
    Result := '';
end;

function TesseractNeedsInstall(): Boolean;
begin
  Result := TesseractInstallDir() = '';
end;

// ---- PATH (HKLM\...\Environment) -------------------------------------------

function IsInSystemPath(Dir: string): Boolean;
var
  Path: string;
begin
  Result := False;
  if RegQueryStringValue(HKLM,
       'SYSTEM\CurrentControlSet\Control\Session Manager\Environment',
       'Path', Path) then
    Result := Pos(';' + LowerCase(Dir) + ';', ';' + LowerCase(Path) + ';') > 0;
end;

procedure AddDirToSystemPath(Dir: string);
var
  OldPath: string;
begin
  if Dir = '' then Exit;
  if IsInSystemPath(Dir) then Exit;

  if not RegQueryStringValue(HKLM,
       'SYSTEM\CurrentControlSet\Control\Session Manager\Environment',
       'Path', OldPath) then
    OldPath := '';

  if (Length(OldPath) > 0) and (OldPath[Length(OldPath)] <> ';') then
    OldPath := OldPath + ';';
  OldPath := OldPath + Dir;

  RegWriteExpandStringValue(HKLM,
    'SYSTEM\CurrentControlSet\Control\Session Manager\Environment',
    'Path', OldPath);
end;

// ---- Pagină descărcare (Tesseract setup + traineddata) ---------------------

procedure InitializeWizard();
begin
  DownloadPage := CreateDownloadPage(
    'Descărcare dependințe',
    'Se descarcă numai componentele opționale selectate.',
    nil);
end;

function AnyTesseractLanguageSelected(): Boolean;
begin
  Result :=
    WizardIsTaskSelected('installlangron') or
    WizardIsTaskSelected('installlangeng') or
    WizardIsTaskSelected('installlangfra') or
    WizardIsTaskSelected('installlangdeu') or
    WizardIsTaskSelected('installlangspa') or
    WizardIsTaskSelected('installlangita') or
    WizardIsTaskSelected('installlanghun') or
    WizardIsTaskSelected('installlangpor') or
    WizardIsTaskSelected('installlangnld') or
    WizardIsTaskSelected('installlangpol') or
    WizardIsTaskSelected('installlangces') or
    WizardIsTaskSelected('installlangslk') or
    WizardIsTaskSelected('installlangukr') or
    WizardIsTaskSelected('installlangrus') or
    WizardIsTaskSelected('installlangtur') or
    WizardIsTaskSelected('installlangbul') or
    WizardIsTaskSelected('installlanghrv') or
    WizardIsTaskSelected('installlangsrp') or
    WizardIsTaskSelected('installlangell') or
    WizardIsTaskSelected('installlanglat');
end;

procedure AddLanguageDownload(TaskName, Url, FileName: string);
begin
  if WizardIsTaskSelected(TaskName) then
    DownloadPage.Add(Url, FileName, '');
end;

function DownloadTesseractDependencies(): Boolean;
var
  WillInstallTess, WillGetLang: Boolean;
begin
  Result := True;
  WillInstallTess := WizardIsTaskSelected('installtesseract');
  WillGetLang     := AnyTesseractLanguageSelected();

  if not (WillInstallTess or WillGetLang) then Exit;
  if WillGetLang and (not WillInstallTess) and TesseractNeedsInstall() then
  begin
    MsgBox('Modelele de limbă necesită Tesseract. Bifează instalarea Tesseract sau debifează limbile opționale.',
           mbError, MB_OK);
    Result := False;
    Exit;
  end;

  DownloadPage.Clear;
  if WillInstallTess then
    DownloadPage.Add('{#TesseractSetupURL}', 'tesseract-setup.exe', '{#TesseractSetupSHA256}');
  AddLanguageDownload('installlangron', '{#TesseractRonURL}', 'ron.traineddata');
  AddLanguageDownload('installlangeng', '{#TesseractEngURL}', 'eng.traineddata');
  AddLanguageDownload('installlangfra', '{#TesseractFraURL}', 'fra.traineddata');
  AddLanguageDownload('installlangdeu', '{#TesseractDeuURL}', 'deu.traineddata');
  AddLanguageDownload('installlangspa', '{#TesseractSpaURL}', 'spa.traineddata');
  AddLanguageDownload('installlangita', '{#TesseractItaURL}', 'ita.traineddata');
  AddLanguageDownload('installlanghun', '{#TesseractHunURL}', 'hun.traineddata');
  AddLanguageDownload('installlangpor', '{#TesseractPorURL}', 'por.traineddata');
  AddLanguageDownload('installlangnld', '{#TesseractNldURL}', 'nld.traineddata');
  AddLanguageDownload('installlangpol', '{#TesseractPolURL}', 'pol.traineddata');
  AddLanguageDownload('installlangces', '{#TesseractCesURL}', 'ces.traineddata');
  AddLanguageDownload('installlangslk', '{#TesseractSlkURL}', 'slk.traineddata');
  AddLanguageDownload('installlangukr', '{#TesseractUkrURL}', 'ukr.traineddata');
  AddLanguageDownload('installlangrus', '{#TesseractRusURL}', 'rus.traineddata');
  AddLanguageDownload('installlangtur', '{#TesseractTurURL}', 'tur.traineddata');
  AddLanguageDownload('installlangbul', '{#TesseractBulURL}', 'bul.traineddata');
  AddLanguageDownload('installlanghrv', '{#TesseractHrvURL}', 'hrv.traineddata');
  AddLanguageDownload('installlangsrp', '{#TesseractSrpURL}', 'srp.traineddata');
  AddLanguageDownload('installlangell', '{#TesseractEllURL}', 'ell.traineddata');
  AddLanguageDownload('installlanglat', '{#TesseractLatURL}', 'lat.traineddata');

  DownloadPage.Show;
  try
    try
      DownloadPage.Download;
      DependenciesReady := True;
    except
      if SuppressibleMsgBox(
           'Descărcarea dependințelor a eșuat:' + #13#10 +
           GetExceptionMessage + #13#10 + #13#10 +
           'Continui instalarea aplicației fără acestea?',
           mbConfirmation, MB_YESNO, IDNO) = IDYES then
        Result := True
      else
        Result := False;
    end;
  finally
    DownloadPage.Hide;
  end;
end;

function DownloadCudaDependencies(): Boolean;
begin
  Result := True;
  if not WizardIsTaskSelected('installcuda') then Exit;
  DownloadPage.Clear;
  DownloadPage.Add('{#CudaTorchURL}', '{#CudaTorchFile}', '{#CudaTorchSHA256}');
  DownloadPage.Add('{#CudaTorchVisionURL}', '{#CudaTorchVisionFile}', '{#CudaTorchVisionSHA256}');
  DownloadPage.Show;
  try
    try
      DownloadPage.Download;
      CudaDependenciesReady := True;
    except
      Log('CUDA download failed: ' + GetExceptionMessage);
      Result := SuppressibleMsgBox(
        'Descărcarea accelerării NVIDIA CUDA nu a fost finalizată sau verificată:' + #13#10 +
        GetExceptionMessage + #13#10 + #13#10 +
        'Continui instalarea cu procesarea pe CPU?',
        mbConfirmation, MB_YESNO, IDYES) = IDYES;
    end;
  finally
    DownloadPage.Hide;
  end;
end;

function NextButtonClick(CurPageID: Integer): Boolean;
begin
  Result := True;
  if CurPageID <> wpReady then Exit;
  // Reset on every visit: unchecked or failed retries must not activate old files.
  DependenciesReady := False;
  CudaDependenciesReady := False;
  Result := DownloadTesseractDependencies();
  if Result then
    Result := DownloadCudaDependencies();
end;

// ---- Copiere traineddata în tessdata ---------------------------------------

procedure CopyTrainedData();
var
  TessDir, TessdataDir, Src: string;
  Names: TArrayOfString;
  I: Integer;
begin
  TessDir := TesseractInstallDir();
  if TessDir = '' then Exit;

  TessdataDir := TessDir + '\tessdata';
  if not DirExists(TessdataDir) then
    ForceDirectories(TessdataDir);

  SetArrayLength(Names, 20);
  Names[0] := 'ron.traineddata';
  Names[1] := 'eng.traineddata';
  Names[2] := 'fra.traineddata';
  Names[3] := 'deu.traineddata';
  Names[4] := 'spa.traineddata';
  Names[5] := 'ita.traineddata';
  Names[6] := 'hun.traineddata';
  Names[7] := 'por.traineddata';
  Names[8] := 'nld.traineddata';
  Names[9] := 'pol.traineddata';
  Names[10] := 'ces.traineddata';
  Names[11] := 'slk.traineddata';
  Names[12] := 'ukr.traineddata';
  Names[13] := 'rus.traineddata';
  Names[14] := 'tur.traineddata';
  Names[15] := 'bul.traineddata';
  Names[16] := 'hrv.traineddata';
  Names[17] := 'srp.traineddata';
  Names[18] := 'ell.traineddata';
  Names[19] := 'lat.traineddata';

  for I := 0 to GetArrayLength(Names) - 1 do
  begin
    Src := ExpandConstant('{tmp}\') + Names[I];
    if WizardIsTaskSelected('installlang' + ChangeFileExt(Names[I], '')) and FileExists(Src) then
      if not CopyFile(Src, TessdataDir + '\' + Names[I], False) then
        MsgBox('Nu pot copia modelul de limbă: ' + Names[I] + #13#10 +
               'Destinație: ' + TessdataDir, mbError, MB_OK);
  end;
end;

// ---- Orchestrare după instalare --------------------------------------------

procedure InstallCudaRuntime();
var
  ResultCode: Integer;
  Parameters: string;
begin
  if not (CudaDependenciesReady and WizardIsTaskSelected('installcuda')) then Exit;
  Parameters := '--install-cuda-runtime --torch-wheel "' +
    ExpandConstant('{tmp}\{#CudaTorchFile}') + '" --torchvision-wheel "' +
    ExpandConstant('{tmp}\{#CudaTorchVisionFile}') + '"';
  WizardForm.StatusLabel.Caption := 'Se verifică și se configurează accelerarea NVIDIA CUDA...';
  WizardForm.FilenameLabel.Caption := '';
  // The helper verifies hashes again, validates imports in a clean process,
  // and publishes gpu_runtime/active.json only after successful activation.
  // CPU files in _internal are never replaced. Child output enters Setup's log.
  try
  if not ExecAndLogOutput(ExpandConstant('{app}\BatchOCR-cli.exe'), Parameters,
                         ExpandConstant('{app}'), SW_HIDE,
                         ewWaitUntilTerminated, ResultCode, nil) then
  begin
    Log('Could not launch CUDA runtime helper: ' + IntToStr(ResultCode));
    SuppressibleMsgBox('Accelerarea NVIDIA CUDA nu a putut fi configurată. ' +
      'Aplicația rămâne disponibilă pe CPU.' + #13#10 +
      SysErrorMessage(ResultCode), mbInformation, MB_OK, IDOK);
  end
  else if ResultCode = 2 then
  begin
    Log('CUDA runtime was not activated: no compatible NVIDIA device/driver.');
    SuppressibleMsgBox('Nu a fost detectată o placă NVIDIA cu driver compatibil. ' +
      'Accelerarea CUDA nu a fost activată; aplicația va folosi CPU.',
      mbInformation, MB_OK, IDOK);
  end
  else if ResultCode <> 0 then
  begin
    Log('CUDA runtime helper failed with code ' + IntToStr(ResultCode));
    SuppressibleMsgBox('Verificarea accelerării NVIDIA CUDA a eșuat (cod ' +
      IntToStr(ResultCode) + '). Aplicația rămâne disponibilă pe CPU.' + #13#10 +
      'Detaliile au fost salvate în jurnalul instalării.',
      mbInformation, MB_OK, IDOK);
  end
  else
    Log('CUDA runtime validated and activated successfully.');
  except
    Log('CUDA helper could not complete: ' + GetExceptionMessage);
    SuppressibleMsgBox('Accelerarea NVIDIA CUDA nu a putut fi configurată. ' +
      'Aplicația rămâne disponibilă pe CPU.' + #13#10 + GetExceptionMessage,
      mbInformation, MB_OK, IDOK);
  end;
end;

procedure CurStepChanged(CurStep: TSetupStep);
var
  ResultCode: Integer;
  TessDir: string;
  SetupExe: string;
begin
  if CurStep <> ssPostInstall then Exit;

  // 1. Instalare Tesseract (silent)
  if DependenciesReady and WizardIsTaskSelected('installtesseract') then
  begin
    SetupExe := ExpandConstant('{tmp}\tesseract-setup.exe');
    if FileExists(SetupExe) then
    begin
      WizardForm.StatusLabel.Caption := 'Se instalează Tesseract OCR (poate dura 1-2 minute)...';
      WizardForm.FilenameLabel.Caption := SetupExe;
      if not Exec(SetupExe,
                  '/S',
                  '', SW_HIDE, ewWaitUntilTerminated, ResultCode) then
        MsgBox('Nu am putut porni instalatorul Tesseract.' + #13#10 +
               'Îl poți instala manual din ' + SetupExe,
               mbError, MB_OK)
      else if ResultCode <> 0 then
        MsgBox('Instalarea Tesseract s-a încheiat cu codul ' + IntToStr(ResultCode) + '.',
               mbInformation, MB_OK);
    end;
  end;

  // 2. Copiere modele de limbă bifate
  if DependenciesReady and AnyTesseractLanguageSelected() then
    CopyTrainedData();

  // 3. Adăugare în PATH (sistem)
  if WizardIsTaskSelected('addtopath') then
  begin
    TessDir := TesseractInstallDir();
    if TessDir <> '' then
      AddDirToSystemPath(TessDir);
  end;

  // 4. Optional application-private CUDA runtime, after CPU files are installed.
  InstallCudaRuntime();
end;
