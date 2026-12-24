import json

from common.api import Api


def test_preferences_round_trip_in_runtime_data_dir(tmp_path, monkeypatch):
    monkeypatch.setenv("BATCHOCR_DATA_DIR", str(tmp_path))
    api = Api()

    saved = api.save_prefs({"anonymize": {"enabled": False}, "_prefsRevision": 4})
    loaded = api.get_prefs()

    assert saved["ok"] is True
    assert loaded == {
        "ok": True,
        "prefs": {"anonymize": {"enabled": False}, "_prefsRevision": 4},
    }
    assert json.loads((tmp_path / "prefs.json").read_text(encoding="utf-8")) == loaded["prefs"]


def test_v4_saved_preferences_migrate_removed_v3_engine(
    tmp_path,
    monkeypatch,
):
    monkeypatch.setenv("BATCHOCR_DATA_DIR", str(tmp_path))
    api = Api()

    result = api.save_prefs(
        {"engine": "dots_mocr", "autoHandwriting": True}
    )

    assert result["ok"] is True
    assert result["prefs"]["engine"] == "tesseract"
    assert result["prefs"]["autoHandwriting"] is False


def test_preferences_save_reports_unwritable_data_path(tmp_path, monkeypatch):
    not_a_directory = tmp_path / "not-a-directory"
    not_a_directory.write_text("occupied", encoding="utf-8")
    monkeypatch.setenv("BATCHOCR_DATA_DIR", str(not_a_directory))

    result = Api().save_prefs({"anonymize": {"enabled": False}})

    assert result["ok"] is False
    assert result["error"]


def test_preferences_reject_non_object_payload(tmp_path, monkeypatch):
    monkeypatch.setenv("BATCHOCR_DATA_DIR", str(tmp_path))

    result = Api().save_prefs(["invalid"])

    assert result["ok"] is False
    assert "obiect JSON" in result["error"]


def test_preferences_reject_empty_non_object_payload(tmp_path, monkeypatch):
    monkeypatch.setenv("BATCHOCR_DATA_DIR", str(tmp_path))

    result = Api().save_prefs([])

    assert result["ok"] is False
    assert "obiect JSON" in result["error"]


def test_preferences_read_reports_corrupt_json(tmp_path, monkeypatch):
    monkeypatch.setenv("BATCHOCR_DATA_DIR", str(tmp_path))
    (tmp_path / "prefs.json").write_text("{broken", encoding="utf-8")

    result = Api().get_prefs()

    assert result["ok"] is False
    assert result["prefs"] == {}
    assert "Nu pot citi preferințele" in result["error"]
