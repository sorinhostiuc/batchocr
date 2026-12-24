import sys
from pathlib import Path


sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from common.api import Api
import common.layout_templates as layout_templates
import common.profiles as profiles_module


def test_api_exposes_layout_profile_import_methods():
    api = Api()

    assert hasattr(api, "pick_layout_template_file")
    assert hasattr(api, "import_layout_template")
    assert hasattr(api, "pick_profile_json_file")
    assert hasattr(api, "import_profile_file")
    assert hasattr(api, "pick_export_profile_json_file")
    assert hasattr(api, "export_profile_file")


def test_layout_template_import_uses_file_stem_as_profile_name(tmp_path, monkeypatch):
    monkeypatch.setattr(layout_templates, "LAYOUT_TEMPLATE_PATH", tmp_path / "layout_templates.json")
    src = tmp_path / "monitor_oficial_universal_layout_template.json"
    src.write_text(
        """{
  "template_id": "monitor_oficial_universal_v1",
  "coordinate_system": {"unit": "percent"},
  "region_classes": [],
  "reading_order": {},
  "ocr_strategy": {}
}""",
        encoding="utf-8",
    )

    imported = layout_templates.import_layout_template(src)

    assert imported["template_id"] == "monitor_oficial_universal_v1"
    assert imported["profile_name"] == "monitor_oficial_universal_layout_template"


def test_profile_json_import_saves_explicit_profile(tmp_path, monkeypatch):
    monkeypatch.setattr(profiles_module, "PROFILE_PATH", tmp_path / "profiles.json")
    src = tmp_path / "profil_monitor.json"
    src.write_text(
        """{
  "profileName": "Monitor Oficial distinct",
  "settings": {
    "engine": "tesseract",
    "ocrLanguages": "ron",
    "formats": ["txt", "docx"],
    "preprocess": {"enabled": true, "deskew": true, "dpi": 300}
  }
}""",
        encoding="utf-8",
    )

    res = Api().import_profile_file(str(src))

    assert res["ok"] is True
    assert res["profile_name"] == "Monitor Oficial distinct"
    assert res["profiles"]["Monitor Oficial distinct"]["engine"] == "tesseract"
    assert res["profiles"]["Monitor Oficial distinct"]["preprocess"]["deskew"] is True


def test_standard_import_normalizes_pro_profile_and_reports_change(
    tmp_path,
    monkeypatch,
):
    monkeypatch.setattr(profiles_module, "PROFILE_PATH", tmp_path / "profiles.json")
    source = tmp_path / "pro-profile.json"
    source.write_text(
        """{
  "profileName": "AI local",
  "settings": {
    "engine": "chandra2",
    "autoHandwriting": true,
    "formats": ["txt", "docx"],
    "chandra": {"maxTokens": 4096}
  }
}""",
        encoding="utf-8",
    )

    result = Api().import_profile_file(str(source))

    assert result["ok"] is True
    saved = result["profiles"]["AI local"]
    assert saved["engine"] == "tesseract"
    assert saved["autoHandwriting"] is False
    assert "chandra" not in saved
    assert any("Tesseract" in text for text in result["normalizations"])


def test_profile_json_export_writes_shareable_shape(tmp_path):
    target = tmp_path / "exported_profile.json"
    settings = {
        "engine": "tesseract",
        "ocrLanguages": "ron+eng",
        "formats": ["txt"],
        "preprocess": {"enabled": True, "dpi": 300},
    }

    res = Api().export_profile_file(str(target), "Profil exportat", settings)

    assert res["ok"] is True
    assert res["path"] == str(target)
    assert target.read_text(encoding="utf-8").startswith("{\n")
    data = __import__("json").loads(target.read_text(encoding="utf-8"))
    assert data == {
        "profileName": "Profil exportat",
        "settings": settings,
    }
