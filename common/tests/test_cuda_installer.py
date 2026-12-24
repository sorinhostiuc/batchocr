"""Installer contracts plus compilation; never execute or install the artifact."""
from pathlib import Path
import re
import shutil
import subprocess

import pytest

ROOT = Path(__file__).resolve().parents[2]
INSTALLER = ROOT / "BatchOCR_win/installer.iss"


def procedure(source, name):
    match = re.search(r"(?im)^(?:function|procedure) " + name + r"\([^\n]*\)[^\n]*\n", source)
    assert match, name
    end = re.search(r"(?im)^(?:function|procedure) ", source[match.end():])
    return source[match.start():match.end() + end.start()] if end else source[match.start():]


def test_cuda_installer_pins_official_matching_wheels_and_default_opt_in():
    source = INSTALLER.read_text(encoding="utf-8")
    defines = dict(re.findall(r'^#define\s+(\w+)\s+"([^"\n]+)"', source, re.M))
    expected = {
        "CudaTorch": ("torch-2.11.0+cu128-cp313-cp313-win_amd64.whl", "6f367e62fd81b75cdf23ca4b75ced834d2db2cf98d1588ac935bde345de9de23"),
        "CudaTorchVision": ("torchvision-0.26.0+cu128-cp313-cp313-win_amd64.whl", "0232cb219927a52d6c98ff202f32d1cdf4802c2195a85fc1f1a0c1b0b4983a4d"),
    }
    for prefix, (filename, digest) in expected.items():
        assert defines[prefix + "File"] == filename
        assert defines[prefix + "URL"] == "https://download-r2.pytorch.org/whl/cu128/" + filename.replace("+", "%2B")
        assert defines[prefix + "SHA256"] == digest
        assert "'{#" + prefix + "SHA256}'" in procedure(source, "DownloadCudaDependencies")
    task = next(line for line in source.splitlines() if line.startswith('Name: "installcuda";'))
    assert "Flags: unchecked" in task and "2,8 GB" in task


def test_cuda_only_selection_and_failed_download_cannot_activate_stale_files():
    source = INSTALLER.read_text(encoding="utf-8")
    next_click = procedure(source, "NextButtonClick")
    assert next_click.index("CudaDependenciesReady := False") < next_click.index("DownloadTesseractDependencies()")
    assert "Result := DownloadCudaDependencies()" in next_click
    cuda_download = procedure(source, "DownloadCudaDependencies")
    assert "DependenciesReady" not in cuda_download.replace("CudaDependenciesReady", "")
    assert cuda_download.index("DownloadPage.Download;") < cuda_download.index("CudaDependenciesReady := True;")
    install = procedure(source, "InstallCudaRuntime")
    assert "CudaDependenciesReady and WizardIsTaskSelected('installcuda')" in install
    assert "--install-cuda-runtime --torch-wheel" in install and "--torchvision-wheel" in install
    assert "ExecAndLogOutput" in install and "ewWaitUntilTerminated" in install
    assert "ResultCode = 2" in install and "ResultCode <> 0" in install
    assert "mbInformation, MB_OK, IDOK" in install and "except" in install
    assert "pip install" not in install and "AddDirToSystemPath" not in install
    uninstall = source.split("[UninstallDelete]", 1)[1].split("[Tasks]", 1)[0]
    assert 'Name: "{app}\\gpu_runtime"' in uninstall
    assert 'Name: "{app}"' not in uninstall
    managed_cleanup = source.split("[InstallDelete]", 1)[1].split("[Files]", 1)[0]
    paths = re.findall(r'Name: "([^"]+)"', managed_cleanup)
    assert set(paths) == {
        r"{app}\_internal\torch", r"{app}\_internal\torchvision",
        r"{app}\_internal\torch-*.dist-info", r"{app}\_internal\torchvision-*.dist-info",
    }


def test_installer_and_runtime_verifier_use_identical_wheel_contract():
    from common import gpu_runtime
    source = INSTALLER.read_text(encoding="utf-8")
    defines = dict(re.findall(r'^#define\s+(\w+)\s+"([^"\n]+)"', source, re.M))
    for package, prefix in (("torch", "CudaTorch"), ("torchvision", "CudaTorchVision")):
        assert defines[prefix + "SHA256"] == gpu_runtime.WHEELS[package]["sha256"]
        assert defines[prefix + "File"] == f"{package}-{gpu_runtime.WHEELS[package]['version']}-cp313-cp313-win_amd64.whl"


def test_actual_installer_compiles_with_tiny_payload(tmp_path):
    candidates = [shutil.which("iscc"), r"C:\Program Files (x86)\Inno Setup 6\ISCC.exe", r"C:\Program Files (x86)\Inno Setup 7\ISCC.exe"]
    compiler = next((str(path) for path in candidates if path and Path(path).is_file()), None)
    if compiler is None:
        pytest.skip("Inno Setup compiler is unavailable")
    stage = tmp_path / "installer"
    stage.mkdir()
    shutil.copy2(INSTALLER, stage / "installer.iss")
    shutil.copy2(ROOT / "BatchOCR_win/app_icon.ico", stage / "app_icon.ico")
    payload = tmp_path / "dist/BatchOCR"
    payload.mkdir(parents=True)
    (payload / "BatchOCR.exe").write_bytes(b"non-executable compiler fixture")
    (payload / "BatchOCR-cli.exe").write_bytes(b"non-executable compiler fixture")
    result = subprocess.run([compiler, "/Q", "/DDistDir=" + str(payload.parent), "/O" + str(tmp_path / "output"), str(stage / "installer.iss")], capture_output=True, text=True, timeout=90)
    assert result.returncode == 0, result.stdout + result.stderr
    artifact = tmp_path / "output/BatchOCR_4.0.0_Setup.exe"
    with artifact.open("rb") as stream:
        assert stream.read(2) == b"MZ"
    assert artifact.stat().st_size > 100_000
