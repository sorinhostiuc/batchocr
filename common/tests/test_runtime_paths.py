import os
from pathlib import Path

from common.api import Api
from common.runtime_paths import runtime_path, user_data_dir


def test_runtime_paths_use_configurable_user_data_dir(tmp_path, monkeypatch):
    monkeypatch.setenv("BATCHOCR_DATA_DIR", str(tmp_path))

    assert user_data_dir() == tmp_path
    assert runtime_path("prefs.json") == tmp_path / "prefs.json"
    assert runtime_path("dictionaries/user_words.txt") == tmp_path / "dictionaries" / "user_words.txt"


def test_runtime_paths_default_to_local_appdata_on_windows(tmp_path, monkeypatch):
    monkeypatch.delenv("BATCHOCR_DATA_DIR", raising=False)
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "LocalAppData"))
    monkeypatch.setattr(os, "name", "nt", raising=False)

    assert user_data_dir() == tmp_path / "LocalAppData" / "BatchOCR"


def test_api_reports_runtime_data_dir(tmp_path, monkeypatch):
    monkeypatch.setenv("BATCHOCR_DATA_DIR", str(tmp_path))

    res = Api().get_runtime_info()

    assert res["ok"] is True
    assert res["data_dir"] == str(tmp_path)
    assert res["paths"]["profiles"] == str(tmp_path / "profiles.json")
    assert res["paths"]["job_history"] == str(tmp_path / "job_history.json")


def test_api_can_open_runtime_data_dir(tmp_path, monkeypatch):
    opened = []
    monkeypatch.setenv("BATCHOCR_DATA_DIR", str(tmp_path))
    monkeypatch.setattr("common.api._open_with_default_app", lambda path: opened.append(path) or True)

    res = Api().open_runtime_data_dir()

    assert res == {"ok": True, "path": str(tmp_path)}
    assert opened == [str(tmp_path)]
    assert tmp_path.is_dir()


def test_verify_script_documents_standard_checks():
    script = Path(__file__).resolve().parents[2] / "verify.ps1"

    assert script.is_file()
    text = script.read_text(encoding="utf-8")
    assert "python -m pytest -p no:cacheprovider common\\tests" in text
    assert "node --check common\\frontend\\src\\main.js" in text
    assert "npm --prefix common\\frontend run build" in text
    assert "npm --prefix common\\frontend ci --no-audit --no-fund" in text
    assert "function Invoke-Checked" in text
    assert "if ($LASTEXITCODE -ne 0)" in text


def test_verify_script_runs_v4_and_frontend_tests():
    script = (Path(__file__).resolve().parents[2] / "verify.ps1").read_text(
        encoding="utf-8"
    )

    assert "common\\tests\\test_v4_engines.py" in script
    assert "npm --prefix common\\frontend test" in script
    assert "BatchOCR_win/main.py" in script
    assert "BatchOCR_mac/main.py" in script
