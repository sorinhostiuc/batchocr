"""Reject polluted build environments and GPU assets in the CPU baseline."""
from __future__ import annotations

import argparse
import importlib.metadata as metadata
import json
import os
from pathlib import Path
import platform
import re
import site
import sys

CPU_VERSIONS = {"torch": "2.11.0+cpu", "torchvision": "0.26.0+cpu"}
_GPU_PACKAGES = {"onnxruntime-gpu", "onnxruntime-directml", "triton", "triton-windows"}
_GPU_DLL = re.compile(
    r"^(?:torch_cuda|c10_cuda|cudart|cublas|cudnn|cufft|curand|cusolver|cusparse|"
    r"cupti|nvrtc|nvjitlink|nvcuda|nvtoolsext|onnxruntime_providers_(?:cuda|tensorrt))",
    re.IGNORECASE,
)


def _canonical(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).lower()


def _inside(path: Path, parent: Path) -> bool:
    try:
        path.resolve().relative_to(parent.resolve())
        return True
    except ValueError:
        return False


def validate_environment(*, require_runtime: bool = True) -> dict:
    if sys.platform != "win32" or platform.python_implementation() != "CPython":
        raise RuntimeError("The CPU release requires Windows CPython.")
    if sys.version_info[:2] != (3, 13) or platform.architecture()[0] != "64bit":
        raise RuntimeError("The CPU release requires CPython 3.13 x64.")
    prefix = Path(sys.prefix).resolve()
    if sys.prefix == sys.base_prefix or not (prefix / "pyvenv.cfg").is_file():
        raise RuntimeError("Build in an isolated venv, never the global Python installation.")
    cfg = (prefix / "pyvenv.cfg").read_text(encoding="utf-8").lower()
    if re.search(r"include-system-site-packages\s*=\s*true", cfg) or site.ENABLE_USER_SITE:
        raise RuntimeError("The build venv must exclude system and user site-packages.")
    if os.environ.get("PYTHONPATH") or os.environ.get("PYTHONHOME"):
        raise RuntimeError("Clear PYTHONPATH and PYTHONHOME before the CPU build.")
    versions = {}
    for distribution in metadata.distributions():
        name = _canonical(distribution.metadata.get("Name", ""))
        if not _inside(Path(distribution.locate_file("")), prefix):
            raise RuntimeError(f"External package in build environment: {name}")
        if name.startswith(("nvidia-", "cuda-", "cupy")) or name in _GPU_PACKAGES:
            raise RuntimeError(f"GPU package must not enter the CPU baseline: {name}")
        versions[name] = distribution.version
    for name, expected in CPU_VERSIONS.items():
        actual = versions.get(name)
        if actual is not None and actual != expected:
            raise RuntimeError(f"Expected {name}=={expected}, found {actual}. Use a fresh CPU venv.")
        if require_runtime and actual is None:
            raise RuntimeError(f"Missing pinned CPU runtime: {name}=={expected}")
    if require_runtime:
        import torch
        import torchvision
        if torch.__version__ != CPU_VERSIONS["torch"] or torch.version.cuda is not None:
            raise RuntimeError("Imported Torch is not the pinned CPU runtime.")
        if torchvision.__version__ != CPU_VERSIONS["torchvision"]:
            raise RuntimeError("Imported Torchvision does not match the CPU runtime.")
        for module in (torch, torchvision):
            if not _inside(Path(module.__file__), prefix):
                raise RuntimeError(f"Imported runtime is outside the build venv: {module.__name__}")
    return {"python": sys.version, "executable": sys.executable, "venv": str(prefix), "packages": versions}


def validate_collected_assets(entries) -> None:
    for entry in entries:
        for value in entry[:2]:
            parts = str(value).replace("\\", "/").split("/")
            if "gpu_runtime" in {part.lower() for part in parts}:
                raise RuntimeError(f"Optional GPU overlay must remain outside the CPU bundle: {value}")
            filename = parts[-1]
            if filename.lower().endswith(".dll") and _GPU_DLL.match(filename):
                raise RuntimeError(f"CUDA library collected into CPU baseline: {value}")


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--environment-only", action="store_true")
    parser.add_argument("--report", type=Path)
    args = parser.parse_args()
    result = validate_environment(require_runtime=not args.environment_only)
    if args.report:
        args.report.parent.mkdir(parents=True, exist_ok=True)
        args.report.write_text(json.dumps(result, indent=2, sort_keys=True), encoding="utf-8")
    print(f"CPU build environment verified: {result['executable']}")


if __name__ == "__main__":
    main()
