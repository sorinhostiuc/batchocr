import json
import sys
from pathlib import Path


sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

import common.api as api_module
from common.api import Api


def test_get_diagnostics_reports_v4_engines_tesseract_and_runtime(monkeypatch, tmp_path):
    monkeypatch.setenv("BATCHOCR_DATA_DIR", str(tmp_path))
    monkeypatch.setattr(
        api_module,
        "list_engines_fast",
        lambda: {"os_native": True, "tesseract": True, "rapidocr": False, "docling": True},
    )
    monkeypatch.setattr(api_module, "find_tesseract", lambda: "C:/Tesseract/tesseract.exe")
    monkeypatch.setattr(api_module, "_list_tesseract_languages", lambda path: ["eng", "ron"])
    monkeypatch.setattr(
        api_module,
        "os_native_info",
        lambda: {"available": True, "label": "Windows OCR", "backend": "winrt-powershell", "languages": ["en-US", "ro-RO"], "has_ron": True},
    )
    monkeypatch.setattr(
        api_module,
        "rapidocr_runtime_info",
        lambda: {"available": False, "backend": "", "ocr_version": "", "lang_rec": "latin"},
    )
    monkeypatch.setattr(api_module, "resolve_docling_ocr_backend", lambda preferred="auto": "tesseract")

    res = Api().get_diagnostics()

    assert res["ok"] is True
    report = res["diagnostics"]
    assert report["app"]["data_dir"] == str(tmp_path)
    assert report["app"]["version"] == "4.0.0"
    assert report["engines"]["available_fast"] == {
        "os_native": True,
        "tesseract": True,
        "rapidocr": False,
        "docling": True,
    }
    assert report["tesseract"] == {
        "found": True,
        "path": "C:/Tesseract/tesseract.exe",
        "languages": ["eng", "ron"],
        "has_ron": True,
    }
    assert any(
        issue["component"] == "RapidOCR" and issue["severity"] == "warning"
        for issue in report["issues"]
    )


def test_diagnostics_issues_explain_missing_tesseract(monkeypatch, tmp_path):
    monkeypatch.setenv("BATCHOCR_DATA_DIR", str(tmp_path))
    monkeypatch.setattr(
        api_module,
        "list_engines_fast",
        lambda: {"os_native": True, "tesseract": False, "rapidocr": False, "docling": True},
    )
    monkeypatch.setattr(api_module, "find_tesseract", lambda: None)
    monkeypatch.setattr(
        api_module,
        "os_native_info",
        lambda: {"available": True, "label": "Windows OCR", "languages": ["ro-RO"], "has_ron": True},
    )
    monkeypatch.setattr(api_module, "rapidocr_runtime_info", lambda: {"available": False})
    monkeypatch.setattr(api_module, "resolve_docling_ocr_backend", lambda preferred="auto": "tesseract")

    report = Api().get_diagnostics()["diagnostics"]

    assert {
        "severity": "error",
        "component": "Tesseract",
        "title": "Tesseract nu este instalat",
        "detail": "Motorul Tesseract nu a fost găsit în PATH sau în locațiile standard.",
        "action": "Instalează Tesseract OCR și adaugă executabilul în PATH, apoi repornește aplicația.",
    } in report["issues"]
    assert any(issue["component"] == "Docling" for issue in report["issues"])


def test_diagnostics_issues_explain_missing_romanian_language(monkeypatch, tmp_path):
    monkeypatch.setenv("BATCHOCR_DATA_DIR", str(tmp_path))
    monkeypatch.setattr(
        api_module,
        "list_engines_fast",
        lambda: {"os_native": True, "tesseract": True, "rapidocr": True, "docling": True},
    )
    monkeypatch.setattr(api_module, "find_tesseract", lambda: "C:/Tesseract/tesseract.exe")
    monkeypatch.setattr(api_module, "_list_tesseract_languages", lambda path: ["eng"])
    monkeypatch.setattr(
        api_module,
        "os_native_info",
        lambda: {"available": True, "label": "Windows OCR", "languages": ["ro-RO"], "has_ron": True},
    )
    monkeypatch.setattr(
        api_module,
        "rapidocr_runtime_info",
        lambda: {"available": True, "backend": "onnxruntime", "ocr_version": "PP-OCRv5"},
    )
    monkeypatch.setattr(api_module, "resolve_docling_ocr_backend", lambda preferred="auto": "rapidocr")

    report = Api().get_diagnostics()["diagnostics"]

    assert any(
        issue["component"] == "Tesseract"
        and issue["severity"] == "warning"
        and "ron.traineddata" in issue["action"]
        for issue in report["issues"]
    )


def test_export_diagnostics_file_writes_json(tmp_path):
    target = tmp_path / "diagnostic"
    report = {"app": {"data_dir": "C:/BatchOCR"}, "tesseract": {"found": False}}

    res = Api().export_diagnostics_file(str(target), report)

    assert res["ok"] is True
    assert res["path"] == str(target.with_suffix(".json"))
    assert json.loads(target.with_suffix(".json").read_text(encoding="utf-8")) == report


def test_api_exposes_diagnostic_methods():
    api = Api()

    assert hasattr(api, "get_diagnostics")
    assert hasattr(api, "pick_diagnostics_json_file")
    assert hasattr(api, "export_diagnostics_file")
