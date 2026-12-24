"""Exercise optional GPU transactions with tiny archives; no real ML imports."""
from __future__ import annotations

import copy
import io
import json
from pathlib import Path
import stat
import subprocess
import sys
import zipfile

import pytest

from common import gpu_runtime as gpu


@pytest.fixture(autouse=True)
def isolated_runtime(monkeypatch, tmp_path):
    monkeypatch.setenv("BATCHOCR_GPU_ROOT", str(tmp_path / "gpu_runtime"))
    monkeypatch.delenv("BATCHOCR_FORCE_CPU", raising=False)
    monkeypatch.delenv("BATCHOCR_SELECTED_GPU_RUNTIME", raising=False)
    monkeypatch.delenv("BATCHOCR_ONNX_CPU", raising=False)
    monkeypatch.setattr(gpu, "_require_platform", lambda: None)
    monkeypatch.setattr(gpu, "_log", lambda message: None)
    monkeypatch.setattr(gpu, "_STATUS", {"mode": "cpu", "reason": "test CPU base"})
    monkeypatch.setattr(gpu, "_DLL_HANDLES", [])
    monkeypatch.setattr(sys, "argv", ["BatchOCR.exe"])
    monkeypatch.setattr(sys, "path", list(sys.path))
    monkeypatch.setattr(sys, "meta_path", list(sys.meta_path))
    for package in ("torch", "torchvision", "transformers", "accelerate"):
        monkeypatch.delitem(sys.modules, package, raising=False)
    cpu = tmp_path / "base/_internal/torch/__init__.py"
    cpu.parent.mkdir(parents=True)
    cpu.write_bytes(b"CPU package must remain unchanged")
    yield
    assert cpu.read_bytes() == b"CPU package must remain unchanged"


@pytest.fixture
def tiny_wheels(monkeypatch, tmp_path):
    pins = copy.deepcopy(gpu.WHEELS)
    wheels = []
    for package, version in (("torch", gpu.TORCH_VERSION), ("torchvision", gpu.VISION_VERSION)):
        path = tmp_path / (package + ".whl")
        with zipfile.ZipFile(path, "w") as archive:
            archive.writestr(package + "/__init__.py", "__version__ = " + repr(version))
            archive.writestr(f"{package}-{version}.dist-info/METADATA", f"Name: {package}\nVersion: {version}\n")
            archive.writestr(package + "/lib/placeholder.txt", "fake DLL directory")
        pins[package]["sha256"] = gpu._sha256(path)
        wheels.append(path)
    monkeypatch.setattr(gpu, "WHEELS", pins)
    return tuple(wheels)


def fail_if_called(*args, **kwargs):
    raise AssertionError("This operation must not run")


@pytest.mark.parametrize("corrupt_index", [0, 1])
def test_hash_failure_never_extracts_or_changes_existing_selection(monkeypatch, tiny_wheels, corrupt_index):
    root = gpu.runtime_root()
    root.mkdir()
    marker = root / "active.json"
    marker.write_bytes(b"previous selection bytes")
    tiny_wheels[corrupt_index].write_bytes(b"wrong or incomplete wheel")
    monkeypatch.setattr(gpu, "_extract_wheel", fail_if_called)
    monkeypatch.setattr(gpu, "_run_probe", fail_if_called)
    with pytest.raises(ValueError, match="SHA256"):
        gpu.install_runtime(*tiny_wheels, root=root)
    assert marker.read_bytes() == b"previous selection bytes"
    assert sorted(p.name for p in root.iterdir()) == ["active.json"]


@pytest.mark.parametrize("member", ["../escape.py", "torch/../../escape.py", "/absolute.py", "C:/escape.py", "torch\\..\\..\\escape.py", "torch/ads:payload"])
def test_wheel_path_traversal_is_rejected(tmp_path, member):
    wheel = tmp_path / "unsafe.whl"
    destination = tmp_path / "stage"
    destination.mkdir()
    with zipfile.ZipFile(wheel, "w") as archive:
        archive.writestr(member, "payload")
    with pytest.raises(ValueError):
        gpu._extract_wheel(wheel, destination, "torch")
    assert not list(destination.rglob("*"))
    assert not (tmp_path / "escape.py").exists()


def test_wheel_symlink_is_rejected(tmp_path):
    wheel = tmp_path / "link.whl"
    member = zipfile.ZipInfo("torch/link")
    member.create_system = 3
    member.external_attr = (stat.S_IFLNK | 0o777) << 16
    with zipfile.ZipFile(wheel, "w") as archive:
        archive.writestr(member, "../../outside")
    with pytest.raises(ValueError, match="link"):
        gpu._extract_wheel(wheel, tmp_path / "stage", "torch")
    assert not (tmp_path / "outside").exists()


def test_install_publishes_selection_only_after_successful_probe(monkeypatch, tiny_wheels):
    root = gpu.runtime_root()
    calls = []
    def probe(stage):
        assert stage.parent == root and stage.name.startswith(".install-")
        assert not (root / "active.json").exists()
        assert not (root / gpu.RUNTIME_ID).exists()
        gpu._read_manifest(stage)
        calls.append(stage)
        return {"ok": True, "mode": "cuda"}
    monkeypatch.setattr(gpu, "_run_probe", probe)
    result = gpu.install_runtime(*tiny_wheels, root=root)
    assert result["ok"] and len(calls) == 1
    assert not calls[0].exists()
    assert gpu.active_runtime(root) == root / gpu.RUNTIME_ID
    assert json.loads((root / "active.json").read_text()) == {"schema": 1, "runtime_id": gpu.RUNTIME_ID}


@pytest.mark.parametrize("report", [{"ok": False, "code": "cuda_unavailable", "error": "no GPU"}, {"ok": False, "error": "DLL failed"}])
def test_failed_probe_removes_only_stage_and_preserves_cpu_and_marker(monkeypatch, tiny_wheels, report):
    root = gpu.runtime_root()
    root.mkdir()
    (root / "active.json").write_bytes(b"existing selection")
    (root / "unrelated.txt").write_text("preserve")
    monkeypatch.setattr(gpu, "_run_probe", lambda stage: dict(report))
    assert gpu.install_runtime(*tiny_wheels, root=root) == report
    assert not (root / gpu.RUNTIME_ID).exists()
    assert (root / "active.json").read_bytes() == b"existing selection"
    assert (root / "unrelated.txt").read_text() == "preserve"
    assert not list(root.glob(".install-*"))


def test_extraction_error_removes_stage_without_touching_other_directories(monkeypatch, tiny_wheels):
    root = gpu.runtime_root()
    root.mkdir()
    keep = root / "keep"
    keep.mkdir()
    def extraction(*args):
        raise ValueError("bad archive")
    monkeypatch.setattr(gpu, "_extract_wheel", extraction)
    with pytest.raises(ValueError, match="bad archive"):
        gpu.install_runtime(*tiny_wheels, root=root)
    assert list(root.iterdir()) == [keep]


@pytest.mark.parametrize("worker", [False, True])
def test_force_cpu_wins_over_inherited_gpu_selection(monkeypatch, tmp_path, worker):
    inherited = tmp_path / "previous_gpu"
    monkeypatch.setenv("BATCHOCR_FORCE_CPU", "1")
    monkeypatch.setenv("BATCHOCR_SELECTED_GPU_RUNTIME", str(inherited))
    monkeypatch.setattr(gpu, "active_runtime", fail_if_called)
    monkeypatch.setattr(gpu, "activate_runtime", fail_if_called)
    monkeypatch.setattr(gpu, "_run_probe", fail_if_called)
    if worker:
        monkeypatch.setattr(sys, "argv", ["BatchOCR.exe", "--multiprocessing-fork", "parent_pid=123"])
    assert gpu.bootstrap() is None
    assert gpu.runtime_status()["mode"] == "cpu"
    assert "BATCHOCR_SELECTED_GPU_RUNTIME" not in gpu.os.environ
    assert gpu.os.environ["BATCHOCR_ONNX_CPU"] == "1"


@pytest.mark.parametrize("marker", ["invalid JSON", '{"schema": 2}', '{"schema": 1, "runtime_id": "../other"}'])
def test_invalid_active_marker_falls_back_to_cpu(monkeypatch, marker):
    root = gpu.runtime_root()
    root.mkdir()
    (root / "active.json").write_text(marker)
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setattr(gpu, "_run_probe", fail_if_called)
    monkeypatch.setenv("BATCHOCR_SELECTED_GPU_RUNTIME", "old")
    assert gpu.bootstrap() is None
    assert gpu.runtime_status()["mode"] == "cpu"
    assert "BATCHOCR_SELECTED_GPU_RUNTIME" not in gpu.os.environ


def test_probe_timeout_is_isolated_and_falls_back_to_cpu(monkeypatch, tmp_path):
    selected = tmp_path / "optional"
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setattr(gpu, "active_runtime", lambda: selected)
    monkeypatch.setattr(gpu, "activate_runtime", fail_if_called)
    monkeypatch.setenv("BATCHOCR_SELECTED_GPU_RUNTIME", str(selected))
    def timeout(command, **kwargs):
        assert kwargs["timeout"] == 120
        assert "BATCHOCR_SELECTED_GPU_RUNTIME" not in kwargs["env"]
        raise subprocess.TimeoutExpired(command, kwargs["timeout"])
    monkeypatch.setattr(subprocess, "run", timeout)
    assert gpu.bootstrap() is None
    assert gpu.runtime_status()["mode"] == "cpu"
    assert "timed out" in gpu.runtime_status()["reason"]


@pytest.mark.parametrize("returncode,stdout,ok", [(0, 'noise\n{"ok": true}\n', True), (1, '{"ok": true}\n', False), (2, '{"ok": false, "code": "cuda_unavailable"}\n', False)])
def test_probe_requires_consistent_exit_status(monkeypatch, tmp_path, returncode, stdout, ok):
    monkeypatch.setattr(subprocess, "run", lambda *a, **k: subprocess.CompletedProcess(a[0], returncode, stdout, "failed"))
    assert gpu._run_probe(tmp_path)["ok"] is ok


def test_cleanup_rejects_non_owned_directory(tmp_path):
    root = tmp_path / "runtime"
    root.mkdir()
    unrelated = tmp_path / ".install-other"
    unrelated.mkdir()
    with pytest.raises(ValueError):
        gpu._remove_owned_stage(unrelated, root)
    assert unrelated.is_dir()


def test_activation_failure_rolls_back_paths_and_dll_handles(monkeypatch, tiny_wheels):
    monkeypatch.setattr(gpu, "_run_probe", lambda stage: {"ok": True})
    gpu.install_runtime(*tiny_wheels)
    selected = gpu.active_runtime()
    before_path, before_meta = list(sys.path), list(sys.meta_path)
    closed = []
    class Handle:
        def close(self):
            closed.append(True)
    count = 0
    def add_dll(path):
        nonlocal count
        count += 1
        if count == 2:
            raise OSError("DLL directory unavailable")
        return Handle()
    monkeypatch.setattr(gpu.os, "add_dll_directory", add_dll, raising=False)
    with pytest.raises(OSError, match="DLL directory"):
        gpu.activate_runtime(selected)
    assert closed == [True]
    assert sys.path == before_path and sys.meta_path == before_meta
    assert gpu._DLL_HANDLES == []
    assert gpu.runtime_status()["mode"] == "cpu"
    assert "BATCHOCR_SELECTED_GPU_RUNTIME" not in gpu.os.environ


def test_incomplete_existing_runtime_is_repaired_after_staged_validation(monkeypatch, tiny_wheels):
    root = gpu.runtime_root()
    destination = root / gpu.RUNTIME_ID
    destination.mkdir(parents=True)
    (destination / "runtime.json").write_text("invalid incomplete manifest")
    (destination / "old.txt").write_text("old runtime")
    def probe(stage):
        assert stage.name.startswith(".install-")
        assert (destination / "old.txt").read_text() == "old runtime"
        assert not (root / "active.json").exists()
        gpu._read_manifest(stage)
        return {"ok": True}
    monkeypatch.setattr(gpu, "_run_probe", probe)
    assert gpu.install_runtime(*tiny_wheels, root=root)["ok"]
    assert gpu.active_runtime(root) == destination
    assert not (destination / "old.txt").exists()
    assert not list(root.glob(".install-*")) and not list(root.glob(".previous-*"))


def test_marker_publication_failure_restores_previous_runtime(monkeypatch, tiny_wheels):
    monkeypatch.setattr(gpu, "_run_probe", lambda path: {"ok": True})
    gpu.install_runtime(*tiny_wheels)
    root = gpu.runtime_root()
    destination = root / gpu.RUNTIME_ID
    (destination / "previous-only.txt").write_text("preserve previous runtime")
    old_marker = (root / "active.json").read_bytes()
    monkeypatch.setattr(gpu, "_run_probe", lambda path: {"ok": path.name.startswith(".install-")})
    writer = gpu.write_json_atomic
    def refuse_marker(path, data, **kwargs):
        if Path(path).name == "active.json":
            raise PermissionError("marker publication denied")
        return writer(path, data, **kwargs)
    monkeypatch.setattr(gpu, "write_json_atomic", refuse_marker)
    with pytest.raises(PermissionError, match="marker publication"):
        gpu.install_runtime(*tiny_wheels)
    assert (root / "active.json").read_bytes() == old_marker
    assert (destination / "previous-only.txt").read_text() == "preserve previous runtime"
    assert not list(root.glob(".install-*")) and not list(root.glob(".previous-*"))


def test_first_marker_failure_never_activates_new_runtime(monkeypatch, tiny_wheels):
    monkeypatch.setattr(gpu, "_run_probe", lambda path: {"ok": True})
    writer = gpu.write_json_atomic
    def refuse_marker(path, data, **kwargs):
        if Path(path).name == "active.json":
            raise PermissionError("marker denied")
        return writer(path, data, **kwargs)
    monkeypatch.setattr(gpu, "write_json_atomic", refuse_marker)
    with pytest.raises(PermissionError, match="marker denied"):
        gpu.install_runtime(*tiny_wheels)
    assert gpu.active_runtime() is None
    assert not list(gpu.runtime_root().glob(".install-*"))


def directory_link(link, target):
    try:
        link.symlink_to(target, target_is_directory=True)
    except OSError as exc:
        pytest.skip(f"Directory symlinks are unavailable: {exc}")


def test_existing_runtime_cannot_redirect_elevated_probe_outside_root(monkeypatch, tiny_wheels, tmp_path):
    root = gpu.runtime_root()
    root.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    directory_link(root / gpu.RUNTIME_ID, outside)
    monkeypatch.setattr(gpu, "_read_manifest", fail_if_called)
    monkeypatch.setattr(gpu, "_run_probe", fail_if_called)
    with pytest.raises(ValueError, match="afara"):
        gpu.install_runtime(*tiny_wheels)
    assert not (root / "active.json").exists()


def test_package_root_cannot_redirect_import_outside_runtime(monkeypatch, tiny_wheels, tmp_path):
    root = gpu.runtime_root()
    destination = root / gpu.RUNTIME_ID
    destination.mkdir(parents=True)
    outside = tmp_path / "outside-package"
    outside.mkdir()
    (outside / "__init__.py").write_text("raise AssertionError('must never import')")
    directory_link(destination / "torch", outside)
    for package, version in (("torch", gpu.TORCH_VERSION), ("torchvision", gpu.VISION_VERSION)):
        if package != "torch":
            (destination / package).mkdir()
            (destination / package / "__init__.py").write_text("")
        metadata = destination / f"{package}-{version}.dist-info"
        metadata.mkdir()
        (metadata / "METADATA").write_text(f"Version: {version}\n")
    gpu.write_json_atomic(destination / "runtime.json", {"schema": 1, "runtime_id": gpu.RUNTIME_ID, "wheel_hashes": {name: pin["sha256"] for name, pin in gpu.WHEELS.items()}})
    with pytest.raises(ValueError):
        gpu._read_manifest(destination)


@pytest.mark.parametrize("encoding", ["ascii", "cp1252"])
def test_helper_error_json_survives_legacy_console_encoding(monkeypatch, encoding):
    message = "Verificarea fișierului a eșuat: componentă CUDA nevalidată."
    def rejected(*args, **kwargs):
        raise ValueError(message)
    monkeypatch.setattr(gpu, "install_runtime", rejected)
    monkeypatch.setattr(sys, "argv", ["BatchOCR-cli.exe", "--install-cuda-runtime", "--torch-wheel", "torch.whl", "--torchvision-wheel", "torchvision.whl"])
    buffer = io.BytesIO()
    stream = io.TextIOWrapper(buffer, encoding=encoding, errors="strict")
    with monkeypatch.context() as context:
        context.setattr(sys, "stdout", stream)
        code = gpu.bootstrap()
        stream.flush()
        output = buffer.getvalue()
    stream.detach()
    assert code == 1
    assert output.isascii()
    assert json.loads(output.decode(encoding)) == {"ok": False, "error": message}
