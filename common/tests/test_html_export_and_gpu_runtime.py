import sys
from pathlib import Path


sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

import common.api as api_module
from common.api import Api


def _preflight_request(**overrides):
    request = {
        "sourceDirs": ["C:/in"],
        "fileSelection": ["C:/in/a.pdf"],
        "outputFormats": ["html"],
        "engineName": "tesseract",
        "ocrLanguages": "ron+eng",
        "inputKinds": ["pdf"],
    }
    request.update(overrides)
    return request


def test_preflight_accepts_html_export_format(monkeypatch):
    monkeypatch.setattr(api_module, "list_engines_fast", lambda: {"tesseract": True})
    monkeypatch.setattr(api_module, "find_tesseract", lambda: "C:/Tesseract/tesseract.exe")
    monkeypatch.setattr(api_module, "_list_tesseract_languages", lambda path: ["ron", "eng"])

    assert Api().preflight_processing(_preflight_request()) == {
        "ok": True,
        "warnings": [],
        "engine": "tesseract",
    }


def test_open_output_file_supports_existing_html(tmp_path, monkeypatch):
    src = tmp_path / "17.pdf"
    src.write_bytes(b"%PDF")
    html = tmp_path / "17.html"
    html.write_text("<!doctype html>", encoding="utf-8")
    opened = []
    monkeypatch.setattr(api_module, "_open_with_default_app", lambda path: opened.append(Path(path).suffix) or True)

    assert Api().open_output_file(str(src), "", "html") is True
    assert opened == [".html"]


def test_save_ocr_corrections_rewrites_existing_html(tmp_path):
    src = tmp_path / "17.pdf"
    src.write_bytes(b"%PDF")
    base = tmp_path / "17"
    (tmp_path / "17.html").write_text("old", encoding="utf-8")
    api_module.write_sidecar(base, {
        "source_path": str(src),
        "dpi": 300,
        "pages": [{
            "page": 1,
            "original_page": 1,
            "width_px": 1000,
            "height_px": 1000,
            "paragraphs": [{"id": "p1", "text": "vechi", "bbox": [0, 0, 1, 1]}],
            "words": [],
        }],
    })

    res = Api().save_ocr_corrections(
        str(src),
        "",
        [{"page": 1, "paragraphs": [{"id": "p1", "text": "nou", "html": ""}]}],
    )

    assert res["ok"] is True
    assert "html" in res["outputs"]
    assert "nou" in (tmp_path / "17.html").read_text(encoding="utf-8")
