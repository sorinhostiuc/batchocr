import sys
from pathlib import Path


sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

import common.api as api_module
from common.api import Api


def _base_request(**overrides):
    request = {
        "sourceDirs": ["C:/in"],
        "fileSelection": ["C:/in/a.pdf"],
        "outputFormats": ["txt"],
        "engineName": "tesseract",
        "ocrLanguages": "ron+eng",
        "inputKinds": ["pdf"],
    }
    request.update(overrides)
    return request


def test_preflight_rejects_missing_export_formats():
    res = Api().preflight_processing(_base_request(outputFormats=[]))

    assert res["ok"] is False
    assert "format" in res["error"].lower()


def test_preflight_warns_about_visual_pdf_redaction_when_anonymization_is_enabled(monkeypatch):
    monkeypatch.setattr(api_module, "list_engines_fast", lambda: {"tesseract": True})
    monkeypatch.setattr(api_module, "find_tesseract", lambda: "C:/Tesseract/tesseract.exe")
    monkeypatch.setattr(api_module, "_list_tesseract_languages", lambda path: ["ron", "eng"])

    res = Api().preflight_processing(_base_request(
        outputFormats=["txt", "pdf"],
        anonymizeOptions={"enabled": True},
    ))

    assert res["ok"] is True
    warning = next(item for item in res["warnings"] if item["code"] == "anonymized_pdf_visual_redaction")
    assert warning["issue"]["component"] == "Anonimizare PDF"
    assert "rasterizat" in warning["message"]


def test_preflight_allows_text_outputs_when_anonymization_is_enabled(monkeypatch):
    monkeypatch.setattr(api_module, "list_engines_fast", lambda: {"tesseract": True})
    monkeypatch.setattr(api_module, "find_tesseract", lambda: "C:/Tesseract/tesseract.exe")
    monkeypatch.setattr(api_module, "_list_tesseract_languages", lambda path: ["ron", "eng"])

    res = Api().preflight_processing(_base_request(
        outputFormats=["txt", "docx", "html"],
        anonymizeOptions={"enabled": True},
    ))

    assert res["ok"] is True


def test_preflight_rejects_unavailable_rapidocr_engine(monkeypatch):
    monkeypatch.setattr(api_module, "list_engines_fast", lambda: {"rapidocr": False})

    res = Api().preflight_processing(_base_request(engineName="rapidocr"))

    assert res["ok"] is False
    assert "RapidOCR" in res["error"]
    assert res["issues"][0]["component"] == "RapidOCR"
    assert "rapidocr onnxruntime" in res["issues"][0]["action"]


def test_preflight_rejects_removed_v3_vlm_engine():
    res = Api().preflight_processing(_base_request(engineName="surya"))

    assert res["ok"] is False
    assert "BatchOCR v4" in res["error"]


def test_preflight_rejects_missing_tesseract_with_diagnostic_issue(monkeypatch):
    monkeypatch.setattr(api_module, "list_engines_fast", lambda: {"tesseract": True})
    monkeypatch.setattr(api_module, "find_tesseract", lambda: None)

    res = Api().preflight_processing(_base_request(engineName="tesseract"))

    assert res["ok"] is False
    assert res["issues"][0]["component"] == "Tesseract"
    assert res["issues"][0]["title"] == "Tesseract nu este instalat"
    assert "PATH" in res["issues"][0]["action"]


def test_preflight_allows_docling_with_rapidocr_even_without_tesseract(monkeypatch):
    monkeypatch.setattr(api_module, "list_engines_fast", lambda: {"docling": True, "rapidocr": True})
    monkeypatch.setattr(api_module, "resolve_docling_ocr_backend", lambda preferred="auto", languages=None: "rapidocr")
    monkeypatch.setattr(api_module, "find_tesseract", lambda: None)

    res = Api().preflight_processing(_base_request(engineName="docling"))

    assert res == {"ok": True, "warnings": [], "engine": "docling"}


def test_preflight_rejects_invalid_tesseract_language(monkeypatch):
    monkeypatch.setattr(api_module, "list_engines_fast", lambda: {"tesseract": True})
    monkeypatch.setattr(api_module, "find_tesseract", lambda: "C:/Tesseract/tesseract.exe")
    monkeypatch.setattr(api_module, "_list_tesseract_languages", lambda path: ["ron"])

    res = Api().preflight_processing(_base_request(ocrLanguages="ron+bad-lang"))

    assert res["ok"] is False
    assert "Coduri Tesseract invalide" in res["error"]
    assert res["issues"][0]["component"] == "Tesseract"
    assert "bad-lang" in res["issues"][0]["detail"]


def test_preflight_warns_about_languages_that_can_be_downloaded(monkeypatch):
    monkeypatch.setattr(api_module, "list_engines_fast", lambda: {"tesseract": True})
    monkeypatch.setattr(api_module, "find_tesseract", lambda: "C:/Tesseract/tesseract.exe")
    monkeypatch.setattr(api_module, "_list_tesseract_languages", lambda path: ["ron"])

    res = Api().preflight_processing(_base_request(ocrLanguages="ron+eng"))

    assert res["ok"] is True
    assert res["warnings"][0]["code"] == "missing_tesseract_languages"
    assert res["warnings"][0]["missing_languages"] == ["eng"]
    assert res["warnings"][0]["issue"]["component"] == "Tesseract"
    assert "eng.traineddata" in res["warnings"][0]["issue"]["action"]


def test_preflight_accepts_os_native_and_rapidocr(monkeypatch):
    monkeypatch.setattr(api_module, "list_engines_fast", lambda: {"os_native": True, "rapidocr": True})

    assert Api().preflight_processing(_base_request(engineName="os_native")) == {
        "ok": True,
        "warnings": [],
        "engine": "os_native",
    }
    assert Api().preflight_processing(_base_request(engineName="rapidocr")) == {
        "ok": True,
        "warnings": [],
        "engine": "rapidocr",
    }


def test_preflight_accepts_valid_tesseract_request(monkeypatch):
    monkeypatch.setattr(api_module, "list_engines_fast", lambda: {"tesseract": True})
    monkeypatch.setattr(api_module, "find_tesseract", lambda: "C:/Tesseract/tesseract.exe")
    monkeypatch.setattr(api_module, "_list_tesseract_languages", lambda path: ["ron", "eng"])

    res = Api().preflight_processing(_base_request())

    assert res == {"ok": True, "warnings": [], "engine": "tesseract"}


def test_preflight_docling_uses_selected_languages_for_backend_and_dependencies(monkeypatch):
    monkeypatch.setattr(api_module, "list_engines_fast", lambda: {"docling": True})
    monkeypatch.setattr(api_module, "find_tesseract", lambda: "tesseract")
    monkeypatch.setattr(api_module, "_list_tesseract_languages", lambda path: ["eng"])

    def resolve(preferred, languages=None):
        assert preferred == "auto"
        assert languages == "ron+eng"
        return "tesseract"

    monkeypatch.setattr(api_module, "resolve_docling_ocr_backend", resolve)
    result = Api().preflight_processing(_base_request(engineName="docling"))
    assert result["ok"]
    assert result["warnings"][0]["missing_languages"] == ["ron"]


def test_unused_docling_backend_does_not_block_another_engine(monkeypatch):
    monkeypatch.setattr(api_module, "list_engines_fast", lambda: {"rapidocr": True})
    result = Api().preflight_processing(_base_request(engineName="rapidocr", doclingOcrBackend="not-installed"))
    assert result["ok"], result


def test_rapidocr_mixed_alphabets_are_rejected_before_start(monkeypatch):
    monkeypatch.setattr(api_module, "list_engines_fast", lambda: {"rapidocr": True})
    result = Api().preflight_processing(_base_request(engineName="rapidocr", ocrLanguages="ron+rus"))
    assert not result["ok"]
    assert "alfabet" in result["error"]
    assert result["issues"][0]["component"] == "Configurare OCR"
