@echo off
setlocal EnableExtensions
set "BATCHOCR_VERSION=4.0.0"
if exist "%~dp0..\VERSION" set /p BATCHOCR_VERSION=<"%~dp0..\VERSION"
cd /d "%~dp0"
set "COMMON_DIR=%~dp0..\common"

rem Ignore an activated/global environment and inherited package overrides.
set "PYTHONPATH="
set "PYTHONHOME="
set "PYTHONNOUSERSITE=1"
set "PIP_CONFIG_FILE=NUL"
set "PIP_INDEX_URL=https://pypi.org/simple"
set "PIP_EXTRA_INDEX_URL="
set "PIP_TARGET="
set "PIP_PREFIX="
set "PIP_USER="
set "PIP_REQUIRE_VIRTUALENV=1"
if not defined BATCHOCR_BUILD_VENV set "BATCHOCR_BUILD_VENV=%LOCALAPPDATA%\BatchOCR\build\venv-cpu-cp313"
for %%I in ("%BATCHOCR_BUILD_VENV%") do set "BATCHOCR_BUILD_VENV=%%~fI"
set "BUILD_PYTHON=%BATCHOCR_BUILD_VENV%\Scripts\python.exe"
rem Every invocation gets fresh Analysis files, including after a CUDA build.
set "BUILD_WORK=%LOCALAPPDATA%\BatchOCR\build\pyinstaller-cpu-%RANDOM%-%RANDOM%"

echo ============================================
echo  BatchOCR v4 Windows CPU Build [%BATCHOCR_VERSION%]
echo  Venv: %BATCHOCR_BUILD_VENV%
echo ============================================

node --version >nul 2>&1
if errorlevel 1 (
    echo ERROR: Node.js is required.
    exit /b 1
)
node -e "if (parseInt(process.version.slice(1)) < 18) process.exit(1)" >nul 2>&1
if errorlevel 1 (
    echo ERROR: Node.js 18 or newer is required.
    exit /b 1
)

echo [1/6] Preparing isolated CPython 3.13 x64 environment...
if not exist "%BUILD_PYTHON%" (
    py -3.13 -I -m venv "%BATCHOCR_BUILD_VENV%"
    if errorlevel 1 exit /b 1
)
"%BUILD_PYTHON%" -I build_cpu_guard.py --environment-only
if errorlevel 1 exit /b 1
"%BUILD_PYTHON%" -I -m pip install --index-url https://pypi.org/simple "pip==26.3" "setuptools==70.2.0"
if errorlevel 1 exit /b 1

echo [2/6] Installing pinned CPU runtime and application dependencies...
"%BUILD_PYTHON%" -I -m pip install --no-deps -r requirements-torch-cpu.txt
if errorlevel 1 exit /b 1
"%BUILD_PYTHON%" -I -m pip install --index-url https://pypi.org/simple -r requirements-build-cpu.txt
if errorlevel 1 exit /b 1
"%BUILD_PYTHON%" -I -m pip check
if errorlevel 1 exit /b 1
"%BUILD_PYTHON%" -I build_cpu_guard.py --report "%BUILD_WORK%\cpu-environment.json"
if errorlevel 1 exit /b 1

echo [3/6] Verifying Hunspell dictionaries...
if not exist "%COMMON_DIR%\dictionaries\ro_RO.dic" goto missing_dictionaries
if not exist "%COMMON_DIR%\dictionaries\ro_RO.aff" goto missing_dictionaries

echo [4/6] Installing locked frontend dependencies and building...
pushd "%COMMON_DIR%\frontend"
if not exist package-lock.json (
    popd
    echo ERROR: package-lock.json is required for a release build.
    exit /b 1
)
call npm ci
if errorlevel 1 (
    popd
    exit /b 1
)
call npm run build
if errorlevel 1 (
    popd
    exit /b 1
)
popd
if not exist "%COMMON_DIR%\dist_frontend\index.html" exit /b 1
if not exist "%COMMON_DIR%\dist_frontend\preview.html" exit /b 1

echo [5/6] Building CPU baseline with fresh PyInstaller Analysis...
"%BUILD_PYTHON%" -I -m PyInstaller --noconfirm --clean --workpath "%BUILD_WORK%" --distpath dist BatchOCR.spec
if errorlevel 1 exit /b 1
copy /y "%BUILD_WORK%\cpu-environment.json" "dist\BatchOCR\cpu-environment.json" >nul
if errorlevel 1 exit /b 1

echo [6/6] Building optional installer...
call :find_iscc
if not defined ISCC (
    echo Inno Setup was not found. The CPU application folder is ready in dist\BatchOCR.
    goto done
)
"%ISCC%" /DMyAppVersion=%BATCHOCR_VERSION% /DDistDir=dist installer.iss
if errorlevel 1 exit /b 1
echo Installer: installer_output\BatchOCR_%BATCHOCR_VERSION%_Setup.exe
goto done

:missing_dictionaries
echo ERROR: common\dictionaries\ro_RO.dic and ro_RO.aff must be present in the source checkout.
exit /b 1

:find_iscc
set "ISCC="
where iscc >nul 2>&1 && set "ISCC=iscc"
if not defined ISCC if exist "C:\Program Files (x86)\Inno Setup 7\ISCC.exe" set "ISCC=C:\Program Files (x86)\Inno Setup 7\ISCC.exe"
if not defined ISCC if exist "C:\Program Files\Inno Setup 7\ISCC.exe" set "ISCC=C:\Program Files\Inno Setup 7\ISCC.exe"
if not defined ISCC if exist "C:\Program Files (x86)\Inno Setup 6\ISCC.exe" set "ISCC=C:\Program Files (x86)\Inno Setup 6\ISCC.exe"
if not defined ISCC if exist "C:\Program Files\Inno Setup 6\ISCC.exe" set "ISCC=C:\Program Files\Inno Setup 6\ISCC.exe"
exit /b 0

:done
echo CPU application: dist\BatchOCR
echo Environment manifest: dist\BatchOCR\cpu-environment.json
endlocal
exit /b 0
