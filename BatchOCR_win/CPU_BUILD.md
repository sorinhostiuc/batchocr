# Windows CPU release build

`build.bat` builds the CPU baseline with CPython 3.13 x64. Its default environment is `%LOCALAPPDATA%\BatchOCR\build\venv-cpu-cp313`; it ignores an activated environment and never installs into global Python. Install the Python launcher (`py -3.13`) and Node.js 18 or newer before running it.

```powershell
.\build.bat
```

`BATCHOCR_BUILD_VENV` selects an existing clean CPU environment or a location where the script creates one. Keep this environment on a local disk; the source checkout may remain on a network drive.

```powershell
$env:BATCHOCR_BUILD_VENV = 'C:\Build\BatchOCR\.venv-cpu'
.\build.bat
```

`requirements-torch-cpu.txt` pins `torch==2.11.0+cpu` and `torchvision==0.26.0+cpu` using the [official PyTorch CPU index](https://download.pytorch.org/whl/cpu). Both have CPython 3.13 Windows x64 wheels. The script installs these two wheels without dependencies, then installs application/build requirements from PyPI under `constraints-cpu-cp313.txt`. This second step resolves the pinned dependencies without substituting a CUDA Torch build.

`constraints-cpu-cp313.txt` records the dependency closure of the tested Windows environment. Torch/Torchvision switch to their CPU variants. Both OpenCV distributions use 4.11.0.86, matching the `cv2` implementation actually exercised by the tests. Pillow remains 10.4.0, which provides a CPython 3.13 Windows wheel. Changing a constraint requires a new dependency-resolution check and runtime tests.

For preparation without running PyInstaller, use an isolated environment explicitly:

```powershell
py -3.13 -I -m venv 'C:\Build\BatchOCR\.venv-cpu'
$buildPython = 'C:\Build\BatchOCR\.venv-cpu\Scripts\python.exe'
$env:PYTHONPATH = ''
$env:PYTHONHOME = ''
$env:PYTHONNOUSERSITE = '1'
& $buildPython -I -m pip install 'pip==26.3' 'setuptools==70.2.0'
& $buildPython -I -m pip install --no-deps -r requirements-torch-cpu.txt
& $buildPython -I -m pip install --index-url https://pypi.org/simple -r requirements-build-cpu.txt
& $buildPython -I -m pip check
& $buildPython -I build_cpu_guard.py
```

`build_cpu_guard.py` rejects global Python, system/user package inheritance, external package paths, CUDA Torch, NVIDIA/CUDA packages, GPU ONNX Runtime and a mismatched Torchvision version. `BatchOCR.spec` runs the guard before package hooks and checks collected assets for CUDA DLLs or an accidentally included `gpu_runtime` overlay. A GPU-capable machine is allowed; installed CUDA packages in the build environment are not.

Each `build.bat` invocation uses a fresh PyInstaller work directory and `--clean`; it cannot reuse Analysis files from the earlier CUDA bundle. The resulting `dist\BatchOCR` directory contains both GUI and CLI executables, shared `_internal` assets and a `cpu-environment.json` manifest with the interpreter and exact installed versions. Distribute the complete directory. Inno Setup is invoked only when its compiler is available.

Windows OCR uses the tested PowerShell/WinRT bridge and the OCR language packs installed in Windows. Python WinRT packages are not required by this baseline. Tesseract remains a separately installed runtime. The optional CUDA runtime offered by the installer is downloaded and activated outside the baseline bundle; it is not part of this CPU build environment.

The guard and constraint checks are build prerequisites, not proof that a release works. Validate the newly frozen Tesseract, Windows OCR, RapidOCR, Docling and anonymization paths before publishing a CPU artifact. An installer compilation does not verify an installer run or the optional CUDA download/activation workflow.
