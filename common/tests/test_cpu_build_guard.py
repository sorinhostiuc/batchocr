import importlib.util
from pathlib import Path
from types import SimpleNamespace

import pytest

_path = Path(__file__).resolve().parents[2] / "BatchOCR_win" / "build_cpu_guard.py"
_spec = importlib.util.spec_from_file_location("batchocr_build_cpu_guard", _path)
guard = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(guard)


@pytest.fixture
def environment(tmp_path, monkeypatch):
    (tmp_path / "pyvenv.cfg").write_text("include-system-site-packages = false\n")
    monkeypatch.setattr(guard.sys, "prefix", str(tmp_path))
    monkeypatch.setattr(guard.sys, "base_prefix", str(tmp_path / "base"))
    monkeypatch.setattr(guard.sys, "platform", "win32")
    monkeypatch.setattr(guard.sys, "version_info", (3, 13, 0))
    monkeypatch.setattr(guard.platform, "python_implementation", lambda: "CPython")
    monkeypatch.setattr(guard.platform, "architecture", lambda: ("64bit", "WindowsPE"))
    monkeypatch.setattr(guard.site, "ENABLE_USER_SITE", False)
    monkeypatch.delenv("PYTHONPATH", raising=False)
    monkeypatch.delenv("PYTHONHOME", raising=False)
    monkeypatch.setattr(guard.metadata, "distributions", lambda: [])
    return tmp_path


def distribution(name, version, root):
    return SimpleNamespace(metadata={"Name": name}, version=version, locate_file=lambda _: root)


def test_guard_allows_empty_isolated_environment_before_dependencies(environment):
    assert guard.validate_environment(require_runtime=False)["venv"] == str(environment.resolve())
    with pytest.raises(RuntimeError, match="Missing pinned CPU"):
        guard.validate_environment()


def test_guard_rejects_global_or_inherited_environment(environment, monkeypatch):
    monkeypatch.setattr(guard.sys, "base_prefix", guard.sys.prefix)
    with pytest.raises(RuntimeError, match="global Python"):
        guard.validate_environment(require_runtime=False)
    monkeypatch.setattr(guard.sys, "base_prefix", str(environment / "base"))
    (environment / "pyvenv.cfg").write_text("include-system-site-packages = true\n")
    with pytest.raises(RuntimeError, match="system and user"):
        guard.validate_environment(require_runtime=False)


@pytest.mark.parametrize("name,version", [
    ("torch", "2.11.0+cu128"), ("torchvision", "0.26.0+cu128"),
    ("nvidia-cudnn-cu12", "9.0"), ("onnxruntime-gpu", "1.32.0"),
    ("onnxruntime-directml", "1.24.0"), ("triton", "3.0"),
])
def test_guard_rejects_gpu_packages_before_hooks(environment, monkeypatch, name, version):
    monkeypatch.setattr(guard.metadata, "distributions", lambda: [distribution(name, version, environment)])
    with pytest.raises(RuntimeError, match="CPU|GPU"):
        guard.validate_environment(require_runtime=False)


def test_guard_rejects_external_packages_and_pythonpath(environment, monkeypatch):
    monkeypatch.setattr(guard.metadata, "distributions", lambda: [distribution("numpy", "2.4.3", environment.parent)])
    with pytest.raises(RuntimeError, match="External package"):
        guard.validate_environment(require_runtime=False)
    monkeypatch.setenv("PYTHONPATH", str(environment.parent))
    with pytest.raises(RuntimeError, match="PYTHONPATH"):
        guard.validate_environment(require_runtime=False)


def test_guard_checks_imported_runtime_not_only_metadata(environment, monkeypatch):
    monkeypatch.setattr(guard.metadata, "distributions", lambda: [
        distribution(name, version, environment) for name, version in guard.CPU_VERSIONS.items()
    ])
    torch = SimpleNamespace(__name__="torch", __version__="2.11.0+cpu", __file__=str(environment / "torch.py"), version=SimpleNamespace(cuda=None))
    vision = SimpleNamespace(__name__="torchvision", __version__="0.26.0+cpu", __file__=str(environment / "torchvision.py"))
    monkeypatch.setitem(guard.sys.modules, "torch", torch)
    monkeypatch.setitem(guard.sys.modules, "torchvision", vision)
    assert guard.validate_environment()["packages"]["torch"] == "2.11.0+cpu"
    torch.version.cuda = "12.8"
    with pytest.raises(RuntimeError, match="Imported Torch"):
        guard.validate_environment()


@pytest.mark.parametrize("asset", ["torch/lib/torch_cuda.dll", "torch/lib/cudnn64_9.dll", "cublasLt64_12.dll", "onnxruntime_providers_cuda.dll", "gpu_runtime/torch/__init__.py"])
def test_asset_check_rejects_cuda_and_optional_overlay(asset):
    with pytest.raises(RuntimeError, match="CUDA|overlay"):
        guard.validate_collected_assets([(asset, "C:/build/source", "BINARY")])
    with pytest.raises(RuntimeError, match="CUDA|overlay"):
        guard.validate_collected_assets([("renamed.dll", asset, "BINARY")])


def test_asset_check_accepts_cpu_and_ordinary_libraries():
    guard.validate_collected_assets([
        ("torch/lib/torch_cpu.dll", "C:/build/torch_cpu.dll", "BINARY"),
        ("torch/lib/c10.dll", "C:/build/c10.dll", "BINARY"),
        ("onnxruntime.dll", "C:/build/onnxruntime.dll", "BINARY"),
    ])
