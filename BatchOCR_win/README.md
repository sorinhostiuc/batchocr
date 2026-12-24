# BatchOCR Windows v4

Use Python 3.13 x64. Run from `BatchOCR_win`:

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install torch==2.11.0+cpu torchvision==0.26.0+cpu --index-url https://download.pytorch.org/whl/cpu
python -m pip install -r requirements.txt
python main.py
```

`common` contains the application code. Windows supports OS Native, Tesseract,
RapidOCR and Docling. User data is stored in `%LOCALAPPDATA%\BatchOCR`.

```powershell
.\build.bat
```

The build creates `dist\BatchOCR\BatchOCR.exe` for the GUI and
`dist\BatchOCR\BatchOCR-cli.exe` for commands that print diagnostics:

```powershell
.\dist\BatchOCR\BatchOCR-cli.exe --list-engines
.\dist\BatchOCR\BatchOCR-cli.exe --download-models rapidocr
.\dist\BatchOCR\BatchOCR-cli.exe --download-models docling
```

Both executables share `_internal`; distribute the complete `BatchOCR` folder.
When Inno Setup 6.4 or newer is installed, `build.bat` also creates
`installer_output\BatchOCR_4.0.0_Setup.exe`. Without its compiler, the script
finishes with the application folder and skips the installer.
The base package uses CPU builds of Torch and TorchVision. The unchecked
**NVIDIA CUDA** installer option downloads approximately 2.8 GB from the official
PyTorch wheel host when selected. It requires a compatible NVIDIA card and
driver; it does not install a driver or the CUDA development toolkit. The GPU
runtime accelerates the Torch workloads used by Docling and Romanian name NER.
RapidOCR keeps its ONNX Runtime backend; this option does not add ONNX CUDA support.

Both downloaded wheels have pinned SHA256 checks, which the installer and the
application helper verify. The helper extracts them into the application's
private `gpu_runtime` directory and activates them only after a separate process
validates the runtime and CUDA device. CPU files in `_internal` remain available.
Download or validation failure keeps CPU processing available and is reported in
the installer. Installation logs include the helper's diagnostic output.

The installer can also install Tesseract and selected language data. Optional
Docling prefetch runs as the original user so models enter that user's cache.
Tesseract installation requires administrative privileges.

`build.bat` uses an isolated environment with pinned CPU dependencies. See
[CPU_BUILD.md](CPU_BUILD.md) for the build contract. The installer uses the same
Torch/TorchVision versions and Python ABI for the optional CUDA runtime.

For a portable installation, download the two pinned wheels listed in
`installer.iss`, then run:

```powershell
.\BatchOCR-cli.exe --install-cuda-runtime --torch-wheel "C:\Downloads\torch-2.11.0+cu128-cp313-cp313-win_amd64.whl" --torchvision-wheel "C:\Downloads\torchvision-0.26.0+cu128-cp313-cp313-win_amd64.whl"
```

The helper needs write access to the application folder. Exit code 0 means the
GPU runtime was validated and activated; exit code 2 means no compatible CUDA
device was available. Other nonzero codes report an installation or validation
failure. The helper does not change global Python packages or the system PATH.
Uninstall removes the application-private GPU runtime; user model caches remain
separate.
