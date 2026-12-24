import re
import builtins
from pathlib import Path

from common.main import download_models


ROOT = Path(__file__).resolve().parents[2]


def _read(relative: str) -> str:
    return (ROOT / relative).read_text(encoding="utf-8")


def test_release_version_is_v4_semver_and_shared_by_packagers():
    version = _read("VERSION").strip()
    assert re.fullmatch(r"4\.\d+\.\d+", version)

    mac_spec = _read("BatchOCR_mac/BatchOCR_mac.spec")
    win_build = _read("BatchOCR_win/build.bat")
    installer = _read("BatchOCR_win/installer.iss")

    assert 'Path(SPECPATH).parent / "VERSION"' in mac_spec
    assert '"CFBundleShortVersionString": APP_VERSION' in mac_spec
    assert '"CFBundleVersion": APP_VERSION' in mac_spec
    assert 'set /p BATCHOCR_VERSION=<"%~dp0..\\VERSION"' in win_build
    assert f'set "BATCHOCR_VERSION={version}"' in win_build

    match = re.search(r'#define MyAppVersion\s+"([^"]+)"', installer)
    assert match and match.group(1) == version
    assert "OutputBaseFilename=BatchOCR_{#MyAppVersion}_Setup" in installer


def test_platform_launchers_call_common_main_directly():
    for path in ("BatchOCR_win/main.py", "BatchOCR_mac/main.py"):
        launcher = _read(path)
        assert "from common.main import run_cli" in launcher
        assert "product_editions" not in launcher


def test_v4_model_download_rejects_removed_v3_vlm_before_import(capsys, monkeypatch):
    original_import = builtins.__import__

    def guarded_import(name, *args, **kwargs):
        if name == "surya" or name.startswith("surya."):
            raise AssertionError("Surya must not be imported by BatchOCR v4")
        return original_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", guarded_import)

    result = download_models("surya")

    assert result != 0
    assert "necunoscută" in capsys.readouterr().out or "BatchOCR v4" in capsys.readouterr().out


def test_windows_and_macos_v4_packages_include_rapidocr_and_exclude_heavy_vlms():
    win_spec = _read("BatchOCR_win/BatchOCR.spec")
    mac_spec = _read("BatchOCR_mac/BatchOCR_mac.spec")
    win_reqs = _read("BatchOCR_win/requirements.txt")
    mac_reqs = _read("BatchOCR_mac/requirements.txt")

    for spec in (win_spec, mac_spec):
        assert 'name="BatchOCR"' in spec
        assert '"rapidocr"' in spec
        assert '"onnxruntime"' in spec
        assert '"surya"' in spec and "excludes=[" in spec
        assert '"chandra"' in spec
        assert '"paddleocr"' in spec
        assert '"vllm"' in spec

    assert "rapidocr" in win_reqs and "onnxruntime" in win_reqs
    assert "docling" in win_reqs
    assert "surya-ocr" not in win_reqs
    assert "chandra-ocr" not in win_reqs

    assert "rapidocr" in mac_reqs and "onnxruntime" in mac_reqs
    assert "pyobjc-framework-Vision" in mac_reqs
    assert "ocrmac" in mac_reqs
    assert "surya-ocr" not in mac_reqs
