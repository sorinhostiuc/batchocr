import json

from common.api import Api
import common.hot_folders as hot_folders
import common.job_history as job_history
import common.profiles as profiles
from common.settings_security import strip_sensitive_settings


SECRET_SETTINGS = {
    "engine": "dots_mocr",
    "vlm": {
        "common": {
            "serverUrl": "https://example.invalid/v1",
            "apiKey": "top-secret",
            "api_key": "duplicate-secret",
        },
        "dots_mocr": {"authorization": "Bearer hidden", "modelName": "model"},
    },
}


def _assert_no_secrets(value):
    encoded = json.dumps(value, ensure_ascii=False).lower()
    assert "top-secret" not in encoded
    assert "duplicate-secret" not in encoded
    assert "bearer hidden" not in encoded
    assert '"apikey"' not in encoded
    assert '"api_key"' not in encoded
    assert '"authorization"' not in encoded


def test_recursive_secret_filter_keeps_non_secret_vlm_settings():
    safe = strip_sensitive_settings(SECRET_SETTINGS)

    _assert_no_secrets(safe)
    assert safe["vlm"]["common"]["serverUrl"] == "https://example.invalid/v1"
    assert safe["vlm"]["dots_mocr"]["modelName"] == "model"


def test_preferences_migrate_old_api_keys_out_of_disk(tmp_path, monkeypatch):
    monkeypatch.setenv("BATCHOCR_DATA_DIR", str(tmp_path))
    prefs_path = tmp_path / "prefs.json"
    prefs_path.write_text(json.dumps(SECRET_SETTINGS), encoding="utf-8")

    result = Api().get_prefs()

    assert result["ok"] is True
    _assert_no_secrets(result["prefs"])
    _assert_no_secrets(json.loads(prefs_path.read_text(encoding="utf-8")))


def test_profiles_and_exports_never_write_api_keys(tmp_path, monkeypatch):
    monkeypatch.setattr(profiles, "PROFILE_PATH", tmp_path / "profiles.json")
    api = Api()

    saved = api.save_profile("VLM sigur", SECRET_SETTINGS)
    export_path = tmp_path / "profile-export.json"
    exported = api.export_profile_file(str(export_path), "VLM sigur", SECRET_SETTINGS)

    assert saved["ok"] is True
    assert exported["ok"] is True
    _assert_no_secrets(json.loads(profiles.PROFILE_PATH.read_text(encoding="utf-8")))
    _assert_no_secrets(json.loads(export_path.read_text(encoding="utf-8")))


def test_legacy_profile_without_anonymization_loads_explicitly_disabled(tmp_path, monkeypatch):
    monkeypatch.setattr(profiles, "PROFILE_PATH", tmp_path / "profiles.json")
    profiles.PROFILE_PATH.write_text(
        json.dumps({"Profil vechi": {"engine": "tesseract", "formats": ["txt"]}}),
        encoding="utf-8",
    )

    loaded = profiles.list_profiles()["Profil vechi"]

    assert loaded["anonymize"]["enabled"] is False
    assert loaded["anonymize"]["cnp"] is True


def test_hot_folder_and_job_history_never_write_api_keys(tmp_path, monkeypatch):
    monkeypatch.setattr(hot_folders, "CONFIG_PATH", tmp_path / "hot_folders.json")
    monkeypatch.setattr(job_history, "ACTIVE_JOB_PATH", tmp_path / "active_job.json")
    monkeypatch.setattr(job_history, "HISTORY_PATH", tmp_path / "job_history.json")
    config = {
        "enabled": True,
        "folders": [str(tmp_path)],
        "settings": SECRET_SETTINGS,
    }
    job = {"id": "job-secret-test", "settings": SECRET_SETTINGS, "files": []}

    saved_config = Api().save_hot_folder_config(config)
    job_history.write_active_job(job)
    job_history.append_history(job)

    assert saved_config["ok"] is True
    _assert_no_secrets(json.loads(hot_folders.CONFIG_PATH.read_text(encoding="utf-8")))
    _assert_no_secrets(json.loads(job_history.ACTIVE_JOB_PATH.read_text(encoding="utf-8")))
    _assert_no_secrets(json.loads(job_history.HISTORY_PATH.read_text(encoding="utf-8")))


def test_appending_history_also_cleans_secrets_from_older_jobs(tmp_path, monkeypatch):
    monkeypatch.setattr(job_history, "HISTORY_PATH", tmp_path / "job_history.json")
    old_job = {"id": "old-secret", "settings": SECRET_SETTINGS}
    job_history.HISTORY_PATH.write_text(json.dumps([old_job]), encoding="utf-8")

    job_history.append_history({"id": "new-safe", "settings": {"engine": "tesseract"}})

    _assert_no_secrets(json.loads(job_history.HISTORY_PATH.read_text(encoding="utf-8")))
