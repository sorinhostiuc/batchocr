# -*- mode: python ; coding: utf-8 -*-
# BatchOCR v4 macOS PyInstaller spec: OS Native (Apple Vision) + Tesseract + RapidOCR (ONNX) + Docling.

from pathlib import Path
from PyInstaller.utils.hooks import collect_all, collect_data_files, copy_metadata


APP_VERSION = (Path(SPECPATH).parent / "VERSION").read_text(encoding="utf-8").strip()

datas = [
    ("../common/dist_frontend", "dist_frontend"),
    ("../common/dictionaries", "dictionaries"),
    ("../common/fonts", "fonts"),
]
binaries = []
hiddenimports = [
    "spylls.hunspell",
    "spylls.hunspell.dictionary",
    "spylls.hunspell.data",
    "spylls.hunspell.algo",
    "PIL",
    "webview",
    "webview.platforms.cocoa",
    "objc",
    "Cocoa",
    "WebKit",
    "Vision",
    "Quartz",
    "ocrmac",
    "docx",
    "docx.oxml",
    "docx.oxml.ns",
    "pdf2docx",
    "pdf2docx.converter",
    "cv2",
    "numpy",
]

for pkg in ("docling", "docling_core", "docling_ibm_models", "docling_parse", "rapidocr", "webview", "rfc3987_syntax"):
    try:
        datas += collect_data_files(pkg)
    except Exception:
        pass

for pkg in (
    "docling",
    "docling-core",
    "docling-ibm-models",
    "docling-parse",
    "docling_core",
    "docling_ibm_models",
    "docling_parse",
    "rapidocr",
    "onnxruntime",
    "ocrmac",
    "pypdfium2",
    "transformers",
    "accelerate",
    "tokenizers",
    "torch",
    "safetensors",
    "huggingface_hub",
    "numpy",
    "pillow",
    "pyyaml",
    "regex",
    "requests",
    "tqdm",
    "packaging",
    "filelock",
    "pydantic",
    "pydantic-settings",
    "typing-extensions",
    "typer",
    "rtree",
    "lxml",
    "beautifulsoup4",
    "scipy",
    "einops",
    "opencv-python",
    "opencv-python-headless",
    "pyobjc-core",
    "pyobjc-framework-Cocoa",
    "pyobjc-framework-WebKit",
    "pyobjc-framework-Vision",
    "pyobjc-framework-Quartz",
    "pywebview",
):
    try:
        datas += copy_metadata(pkg)
    except Exception:
        pass


# Torch has a dedicated PyInstaller hook; collecting it here duplicates its
# complete recursive scan. Transformers needs explicit lazy model families,
# not every unrelated architecture installed in the build environment.
def _include_runtime_module(name):
    if any(part in {"tests", "testing", "benchmarks"} for part in name.split(".")):
        return False
    if name.startswith("transformers.models."):
        family = name.split(".")[2]
        return family in {"auto", "bert", "rt_detr", "rt_detr_v2", "timm_backbone", "timm_wrapper"}
    if name.startswith("rapidocr.inference_engine."):
        return name.split(".")[2] in {"onnxruntime", "base"}
    return not name.startswith("onnxruntime.quantization")


for pkg in (
    "docling",
    "docling_core",
    "docling_ibm_models",
    "docling_parse",
    "rapidocr",
    "onnxruntime",
    "ocrmac",
    "pypdfium2",
    "pypdfium2_raw",
    "transformers",
    "accelerate",
    "tokenizers",
    "safetensors",
    "huggingface_hub",
    "webview",
):
    try:
        d, b, h = collect_all(pkg, filter_submodules=_include_runtime_module)
        datas += d
        binaries += b
        hiddenimports += h
    except Exception:
        pass


a = Analysis(
    ["main.py"],
    pathex=[".."],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[
        "PyQt5",
        "PyQt6",
        "PySide2",
        "PySide6",
        "pytest",
        "IPython",
        "notebook",
        "jupyter",
        "surya",
        "chandra",
        "easyocr",
        "openai",
        "paddleocr",
        "vllm",
    ],
    noarchive=False,
    optimize=0,
)
# A failed pip upgrade can leave renamed ~ib/~orch folders inside installed
# packages. Hooks may collect these obsolete DLL copies as runtime assets.
def _runtime_asset(entry):
    return not any(part.startswith("~") for part in entry[0].replace("\\", "/").split("/"))


a.binaries = [entry for entry in a.binaries if _runtime_asset(entry)]
a.datas = [entry for entry in a.datas if _runtime_asset(entry)]
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="BatchOCR",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
)

coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    upx_exclude=[],
    name="BatchOCR",
)

app = BUNDLE(
    coll,
    name="BatchOCR.app",
    bundle_identifier="eu.paperio.batchocr",
    info_plist={
        "CFBundleIdentifier": "eu.paperio.batchocr",
        "CFBundleName": "BatchOCR",
        "CFBundleDisplayName": "BatchOCR",
        "CFBundleShortVersionString": APP_VERSION,
        "CFBundleVersion": APP_VERSION,
        "LSMinimumSystemVersion": "12.0",
        "NSHighResolutionCapable": True,
        "NSRequiresAquaSystemAppearance": False,
    },
)
