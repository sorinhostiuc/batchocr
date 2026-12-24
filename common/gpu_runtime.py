"""Optional, isolated CUDA runtime for the Windows CPU distribution.

Only pinned official wheels are accepted. A clean child process validates the
optional runtime before it can affect the GUI or multiprocessing workers.
"""
from __future__ import annotations

import argparse
import hashlib
import importlib
import importlib.abc
import importlib.machinery
import json
import os
from pathlib import Path, PurePosixPath
import shutil
import stat
import subprocess
import sys
import tempfile
import uuid
import zipfile

from .runtime_paths import logs_dir, user_data_dir, write_json_atomic

# Torch can query platform during import, before common.main is imported.
if sys.platform == "win32":
    import platform as _platform
    if hasattr(_platform, "_wmi"):
        _platform._wmi = None

RUNTIME_ID = "torch-2.11.0-cu128-cp313-win_amd64"
TORCH_VERSION = "2.11.0+cu128"
VISION_VERSION = "0.26.0+cu128"
WHEELS = {
    "torch": {
        "sha256": "6f367e62fd81b75cdf23ca4b75ced834d2db2cf98d1588ac935bde345de9de23",
        "version": TORCH_VERSION,
        "roots": {"torch", "torchgen", "functorch", f"torch-{TORCH_VERSION}.dist-info"},
    },
    "torchvision": {
        "sha256": "0232cb219927a52d6c98ff202f32d1cdf4802c2195a85fc1f1a0c1b0b4983a4d",
        "version": VISION_VERSION,
        "roots": {"torchvision", "torchvision.libs", f"torchvision-{VISION_VERSION}.dist-info"},
    },
}
_PACKAGE_ROOTS = {"torch", "torchvision", "torchgen", "functorch"}
_DLL_HANDLES = []
_STATUS = {"mode": "cpu", "reason": "Pachetul de bază pentru CPU"}


def runtime_root() -> Path:
    override = os.environ.get("BATCHOCR_GPU_ROOT")
    if override:
        return Path(override).expanduser().resolve()
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent / "gpu_runtime"
    return user_data_dir() / "gpu_runtime"


def runtime_status() -> dict:
    return dict(_STATUS)


def _log(message: str) -> None:
    try:
        target = logs_dir() / "gpu-runtime.log"
        target.parent.mkdir(parents=True, exist_ok=True)
        with target.open("a", encoding="utf-8") as stream:
            stream.write(message.rstrip() + "\n")
    except OSError:
        pass


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(8 * 1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _require_platform() -> None:
    import struct
    if sys.platform != "win32" or struct.calcsize("P") != 8 or sys.version_info[:2] != (3, 13):
        raise ValueError("Componenta CUDA necesită distribuția Windows x64 cu Python 3.13.")


def _read_manifest(path: Path) -> dict:
    path = path.resolve()
    manifest = json.loads((path / "runtime.json").read_text(encoding="utf-8"))
    if manifest.get("runtime_id") != RUNTIME_ID or manifest.get("schema") != 1:
        raise ValueError("Versiunea componentei CUDA nu corespunde aplicației.")
    if manifest.get("wheel_hashes") != {key: value["sha256"] for key, value in WHEELS.items()}:
        raise ValueError("Manifestul CUDA nu identifică pachetele verificate.")
    for package, version in (("torch", TORCH_VERSION), ("torchvision", VISION_VERSION)):
        for component in (path / package, path / package / "lib", path / f"{package}-{version}.dist-info"):
            if not component.resolve().is_relative_to(path):
                raise ValueError("Componenta CUDA conține un director din afara instalării.")
        if not (path / package / "__init__.py").is_file():
            raise ValueError(f"Componenta CUDA este incompletă: {package}.")
        metadata = path / f"{package}-{version}.dist-info" / "METADATA"
        if not metadata.is_file() or f"Version: {version}" not in metadata.read_text(encoding="utf-8"):
            raise ValueError(f"Metadatele CUDA sunt invalide: {package}.")
    return manifest


def active_runtime(root: Path | None = None) -> Path | None:
    root = (root or runtime_root()).resolve()
    marker = root / "active.json"
    if not marker.is_file():
        return None
    data = json.loads(marker.read_text(encoding="utf-8"))
    if data != {"schema": 1, "runtime_id": RUNTIME_ID}:
        raise ValueError("Selecția componentei CUDA este invalidă.")
    candidate = (root / RUNTIME_ID).resolve()
    if candidate.parent != root:
        raise ValueError("Componenta CUDA trebuie să fie în folderul aplicației.")
    _read_manifest(candidate)
    return candidate


class _OverlayFinder(importlib.abc.MetaPathFinder):
    """Keep the complete optional packages ahead of embedded CPU modules."""
    def __init__(self, path: Path):
        self.path = str(path)

    def find_spec(self, fullname, path=None, target=None):
        if fullname.split(".", 1)[0] not in _PACKAGE_ROOTS:
            return None
        search_path = [self.path] if path is None else path
        spec = importlib.machinery.PathFinder.find_spec(fullname, search_path, target)
        if spec is None:
            raise ModuleNotFoundError(f"No module named {fullname!r} in the CUDA runtime", name=fullname)
        return spec


def activate_runtime(path: Path) -> None:
    path = path.resolve()
    _read_manifest(path)
    if any(name in sys.modules for name in ("torch", "torchvision", "transformers", "accelerate")):
        raise RuntimeError("Componenta CUDA trebuie selectată înainte de încărcarea modelelor.")
    handles = []
    try:
        if hasattr(os, "add_dll_directory"):
            for directory in (path / "torch" / "lib", path / "torchvision", path / "torchvision.libs"):
                if directory.is_dir():
                    handles.append(os.add_dll_directory(str(directory)))
    except Exception:
        for handle in handles:
            handle.close()
        raise
    _DLL_HANDLES.extend(handles)
    sys.path.insert(0, str(path))
    sys.meta_path.insert(0, _OverlayFinder(path))
    importlib.invalidate_caches()
    os.environ["BATCHOCR_SELECTED_GPU_RUNTIME"] = str(path)
    _STATUS.update(mode="cuda", path=str(path), reason="Componentă NVIDIA CUDA verificată")


def probe_runtime(path: Path) -> dict:
    _require_platform()
    activate_runtime(path)
    import importlib.metadata
    import torch
    import torchvision
    if torch.__version__ != TORCH_VERSION or torchvision.__version__ != VISION_VERSION:
        raise RuntimeError("Versiunile Torch/Torchvision încărcate nu corespund componentei CUDA.")
    for package in (torch, torchvision):
        if not Path(package.__file__).resolve().is_relative_to(path.resolve()):
            raise RuntimeError("Python a încărcat biblioteci din afara componentei CUDA.")
    if importlib.metadata.version("torch") != TORCH_VERSION or importlib.metadata.version("torchvision") != VISION_VERSION:
        raise RuntimeError("Metadatele Torch/Torchvision provin din altă distribuție.")
    if not torch.cuda.is_available():
        return {"ok": False, "code": "cuda_unavailable", "error": "Nu există o placă NVIDIA și un driver CUDA compatibile; aplicația continuă pe CPU."}
    tensor = torch.tensor([2.0, 3.0], device="cuda")
    if float((tensor * tensor).sum().item()) != 13.0:
        raise RuntimeError("Calculul de verificare CUDA a eșuat.")
    boxes = torch.tensor([[0, 0, 10, 10], [0, 0, 10, 10]], dtype=torch.float32, device="cuda")
    scores = torch.tensor([0.9, 0.8], device="cuda")
    if torchvision.ops.nms(boxes, scores, 0.5).tolist() != [0]:
        raise RuntimeError("Verificarea extensiei CUDA Torchvision a eșuat.")
    torch.cuda.synchronize()
    return {"ok": True, "mode": "cuda", "torch": torch.__version__, "torchvision": torchvision.__version__, "device": torch.cuda.get_device_name(0)}


def _probe_command(path: Path) -> list[str]:
    if getattr(sys, "frozen", False):
        cli = Path(sys.executable).with_name("BatchOCR-cli.exe")
        executable = cli if cli.is_file() else Path(sys.executable)
        return [str(executable), "--probe-cuda-runtime", str(path)]
    return [sys.executable, "-m", "common.gpu_runtime", "--probe-cuda-runtime", str(path)]


def _run_probe(path: Path) -> dict:
    env = os.environ.copy()
    env.pop("BATCHOCR_SELECTED_GPU_RUNTIME", None)
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if sys.platform == "win32" else 0
    try:
        result = subprocess.run(
            _probe_command(path), capture_output=True, text=True, encoding="utf-8", errors="replace",
            env=env, timeout=120, creationflags=flags,
            cwd=str(Path(__file__).resolve().parents[1]) if not getattr(sys, "frozen", False) else str(Path(sys.executable).parent),
        )
        for line in reversed(result.stdout.splitlines()):
            try:
                report = json.loads(line)
            except ValueError:
                continue
            if isinstance(report, dict) and "ok" in report:
                if result.returncode and report.get("ok"):
                    break
                return report
        return {"ok": False, "error": (result.stderr or result.stdout or f"Procesul CUDA a ieșit cu codul {result.returncode}.")[-2000:]}
    except (OSError, subprocess.TimeoutExpired) as exc:
        return {"ok": False, "error": str(exc)}


def _extract_wheel(wheel: Path, destination: Path, package: str) -> None:
    with zipfile.ZipFile(wheel) as archive:
        for member in archive.infolist():
            name = member.filename
            relative = PurePosixPath(name)
            if "\\" in name or relative.is_absolute() or any(p in {"..", "."} or ":" in p for p in relative.parts):
                raise ValueError("Pachetul CUDA conține o cale invalidă.")
            if stat.S_ISLNK(member.external_attr >> 16):
                raise ValueError("Pachetul CUDA conține un link neacceptat.")
            if not relative.parts or relative.parts[0] not in WHEELS[package]["roots"]:
                continue
            output = destination.joinpath(*relative.parts)
            if not output.resolve().is_relative_to(destination.resolve()):
                raise ValueError("Pachetul CUDA depășește directorul de instalare.")
            if member.is_dir():
                output.mkdir(parents=True, exist_ok=True)
            else:
                output.parent.mkdir(parents=True, exist_ok=True)
                with archive.open(member) as source, output.open("wb") as target:
                    shutil.copyfileobj(source, target, 8 * 1024 * 1024)


def _remove_owned_stage(path: Path, root: Path) -> None:
    resolved = path.resolve()
    if resolved.parent != root.resolve() or not resolved.name.startswith((".install-", ".previous-")):
        raise ValueError("Directorul temporar CUDA nu aparține acestei instalări.")
    shutil.rmtree(resolved)


def install_runtime(torch_wheel: Path, torchvision_wheel: Path, root: Path | None = None) -> dict:
    _require_platform()
    root = (root or runtime_root()).resolve()
    for package, wheel in (("torch", torch_wheel), ("torchvision", torchvision_wheel)):
        if _sha256(wheel) != WHEELS[package]["sha256"]:
            raise ValueError(f"Verificarea SHA256 a pachetului {package} a eșuat. Instalarea CPU rămâne disponibilă.")
    root.mkdir(parents=True, exist_ok=True)
    destination = root / RUNTIME_ID
    if destination.resolve().parent != root:
        raise ValueError("Componenta CUDA existentă indică un folder din afara aplicației.")
    if destination.exists():
        try:
            _read_manifest(destination)
            report = _run_probe(destination)
        except (ValueError, OSError):
            report = {"ok": False}
        if report.get("ok"):
            write_json_atomic(root / "active.json", {"schema": 1, "runtime_id": RUNTIME_ID})
            return report
        if report.get("code") == "cuda_unavailable":
            return report
    stage = Path(tempfile.mkdtemp(prefix=".install-", dir=root))
    previous = None
    committed = False
    try:
        _extract_wheel(torch_wheel, stage, "torch")
        _extract_wheel(torchvision_wheel, stage, "torchvision")
        write_json_atomic(stage / "runtime.json", {"schema": 1, "runtime_id": RUNTIME_ID,
            "wheel_hashes": {key: value["sha256"] for key, value in WHEELS.items()}})
        report = _run_probe(stage)
        if not report.get("ok"):
            return report
        if destination.exists():
            previous = root / (".previous-" + uuid.uuid4().hex)
            os.replace(destination, previous)
        promoted = False
        try:
            os.replace(stage, destination)
            promoted = True
            write_json_atomic(root / "active.json", {"schema": 1, "runtime_id": RUNTIME_ID})
        except Exception:
            if promoted:
                os.replace(destination, stage)
            if previous is not None:
                os.replace(previous, destination)
                previous = None
            raise
        committed = True
        report["path"] = str(destination)
        return report
    finally:
        if stage.exists():
            _remove_owned_stage(stage, root)
        if committed and previous is not None and previous.exists():
            try:
                _remove_owned_stage(previous, root)
            except OSError as exc:
                _log("Copia CUDA anterioară este încă folosită: " + str(exc))


def _set_cpu(reason: str) -> None:
    os.environ.pop("BATCHOCR_SELECTED_GPU_RUNTIME", None)
    _STATUS.clear()
    _STATUS.update(mode="cpu", reason=reason)


def bootstrap() -> int | None:
    """Handle setup helpers, then select the runtime before any ML imports."""
    command = sys.argv[1] if len(sys.argv) > 1 else ""
    if command in {"--install-cuda-runtime", "--probe-cuda-runtime"}:
        parser = argparse.ArgumentParser()
        parser.add_argument("--install-cuda-runtime", action="store_true")
        parser.add_argument("--probe-cuda-runtime", type=Path)
        parser.add_argument("--torch-wheel", type=Path)
        parser.add_argument("--torchvision-wheel", type=Path)
        parser.add_argument("--target-root", type=Path)
        args = parser.parse_args()
        try:
            if args.probe_cuda_runtime:
                result = probe_runtime(args.probe_cuda_runtime)
            else:
                if not args.torch_wheel or not args.torchvision_wheel:
                    raise ValueError("Sunt necesare ambele pachete Torch și Torchvision.")
                result = install_runtime(args.torch_wheel, args.torchvision_wheel, args.target_root)
        except Exception as exc:
            result = {"ok": False, "error": str(exc)}
        # Setup captures this JSON through a pipe; ASCII also works with legacy
        # Windows console encodings that cannot represent Romanian diacritics.
        print(json.dumps(result, ensure_ascii=True))
        return 0 if result.get("ok") else (2 if result.get("code") == "cuda_unavailable" else 1)
    if os.environ.get("BATCHOCR_FORCE_CPU") == "1":
        _set_cpu("CPU selectat explicit")
        os.environ["BATCHOCR_ONNX_CPU"] = "1"
        return None
    if sys.platform != "win32":
        return None
    try:
        selected = active_runtime()
        if selected is None:
            _set_cpu("Componenta CUDA opțională nu este instalată")
            return None
        worker = command == "--multiprocessing-fork" or (
            command == "-c" and any("multiprocessing" in value for value in sys.argv[2:])
        )
        inherited = os.environ.get("BATCHOCR_SELECTED_GPU_RUNTIME")
        if worker:
            if inherited and Path(inherited).resolve() == selected:
                activate_runtime(selected)
            else:
                _set_cpu("Worker CPU")
            return None
        report = _run_probe(selected)
        if report.get("ok"):
            activate_runtime(selected)
        else:
            reason = str(report.get("error") or "Verificarea CUDA a eșuat")
            _set_cpu(reason)
            _log("Pornire pe CPU: " + reason)
    except Exception as exc:
        _set_cpu(str(exc))
        _log("Pornire pe CPU: " + str(exc))
    return None


if __name__ == "__main__":
    sys.exit(bootstrap() or 0)
