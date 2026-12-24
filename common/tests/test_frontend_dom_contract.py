import re
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]


def test_direct_event_listener_selectors_exist_in_html():
    html = (ROOT / "frontend" / "index.html").read_text(encoding="utf-8")
    js = (ROOT / "frontend" / "src" / "main.js").read_text(encoding="utf-8")

    ids = set(re.findall(r'id="([^"]+)"', html))
    direct_event_ids = set(re.findall(r"""\$\(["']#([^"']+)["']\)\.addEventListener""", js))

    assert sorted(direct_event_ids - ids) == []


def test_js_drop_does_not_use_basename_as_path():
    js = (ROOT / "frontend" / "src" / "main.js").read_text(encoding="utf-8")

    assert "file.path || file.pywebviewFullPath || file.name" not in js
    assert (
        "file.path || file.pywebviewFullPath || ''" in js
        or 'file.path || file.pywebviewFullPath || ""' in js
    )


def test_profile_load_and_json_import_are_separate_actions():
    js = (ROOT / "frontend" / "src" / "main.js").read_text(encoding="utf-8")
    html = (ROOT / "frontend" / "index.html").read_text(encoding="utf-8")

    assert 'id="btn-settings-open" class="btn" hidden' not in html
    assert 'id="btn-profile-add-json"' in html
    assert 'id="btn-profile-export-json"' in html
    assert "$('#btn-profile-load').addEventListener('click', loadSelectedProfile)" in js
    assert "$('#btn-profile-add-json').addEventListener('click', importProfileJson)" in js
    assert "$('#btn-profile-export-json').addEventListener('click', exportCurrentProfileJson)" in js
    assert "async function importProfileJson" in js
    assert "async function exportCurrentProfileJson" in js
    assert "api.pick_profile_json_file" in js
    assert "api.import_profile_file" in js
    assert "api.pick_export_profile_json_file" in js
    assert "api.export_profile_file" in js


def test_settings_show_runtime_data_location_instead_of_common_json_paths():
    js = (ROOT / "frontend" / "src" / "main.js").read_text(encoding="utf-8")
    html = (ROOT / "frontend" / "index.html").read_text(encoding="utf-8")

    assert 'id="runtime-data-dir"' in html
    assert 'id="btn-runtime-data-dir-open"' in html
    assert "async function loadRuntimeInfo" in js
    assert "async function openRuntimeDataDir" in js
    assert "api.get_runtime_info" in js
    assert "api.open_runtime_data_dir" in js
    assert "$('#btn-runtime-data-dir-open').addEventListener('click', openRuntimeDataDir)" in js
    assert "common/profiles.json" not in html
    assert "common/job_history.json" not in html


def test_preprocess_toolbar_exposes_job_specific_categories():
    js = (ROOT / "frontend" / "src" / "main.js").read_text(encoding="utf-8")

    match = re.search(r"const categoryOrder = \[(.*?)\];", js, re.DOTALL)
    assert match, "categoryOrder not found"
    categories = match.group(1)

    for label in ("Motor OCR", "Export", "Header/Footer", "Anonimizare", "Scanner"):
        assert label in categories
    for label in ("Pagini", "Preprocesare", "Tabel", "Imagini"):
        assert label in categories
    for label in ("Profiluri", "Alte setări"):
        assert label not in categories


def test_preprocess_button_does_not_open_general_settings_drawer():
    js = (ROOT / "frontend" / "src" / "main.js").read_text(encoding="utf-8")

    match = re.search(r"async function renderWorkbenchPreprocess\(\) \{(.*?)\n\}", js, re.DOTALL)
    assert match, "renderWorkbenchPreprocess not found"

    assert "openSettingsDrawer()" not in match.group(1)


def test_preprocess_toolbar_uses_job_draft_instead_of_persisting_defaults():
    js = (ROOT / "frontend" / "src" / "main.js").read_text(encoding="utf-8")

    assert "let jobSettingsDraft = null;" in js
    assert "let suppressPreferencePersistence = false;" in js
    assert "function ensureJobSettingsDraft" in js
    assert "function saveJobDraftFromUI" in js
    assert "if (suppressPreferencePersistence) return;" in js
    assert "if (!jobSettingsDraft) saveFormatPrefs();" in js


def test_general_settings_changes_also_update_active_job_draft():
    js = (ROOT / "frontend" / "src" / "main.js").read_text(encoding="utf-8")

    assert "Object.assign(jobSettingsDraft, cloneSettingsObject(patch));" in js
    assert "controalele job-only folosesc suppressPreferencePersistence" in js


def test_api_keys_are_filtered_before_persistence():
    js = (ROOT / "frontend" / "src" / "main.js").read_text(encoding="utf-8")
    prefs_js = (ROOT / "frontend" / "src" / "prefs-store.mjs").read_text(encoding="utf-8")

    assert "export function stripSensitiveSettings(value)" in prefs_js
    assert "from './prefs-store.mjs'" in js
    assert "const safePatch = stripSensitiveSettings(patch || {});" in js
    assert "currentProfileSettings({ includeSecrets: true })" in js


def test_manual_sidecars_are_coalesced_flushed_and_errors_are_visible():
    js = (ROOT / "frontend" / "src" / "main.js").read_text(encoding="utf-8")

    assert "function queueLatestManualSidecarSave" in js
    assert "async function flushManualSidecarSaves" in js
    assert "const manualSave = await flushManualSidecarSaves();" in js
    assert "OCR-ul nu pornește până nu se salvează zonele manuale" in js
    assert "api.save_anon_boxes(path, page, boxes || []).catch(() => {});" not in js
    assert "api.save_preprocess_regions(path, page, manual).catch(() => {});" not in js
    assert "await loadManualAnonBoxesDurable(path, page)" in js


def test_preferences_choose_newer_revision_and_durable_legacy_state():
    js = (ROOT / "frontend" / "src" / "main.js").read_text(encoding="utf-8")
    prefs_js = (ROOT / "frontend" / "src" / "prefs-store.mjs").read_text(encoding="utf-8")

    assert "export function chooseStartupPrefs" in prefs_js
    assert "if (localRevision > durableRevision) return local;" in prefs_js
    assert "if (durableRevision > localRevision) return durable;" in prefs_js
    assert "const selected = durableHasData ? durable" in prefs_js
    assert "durableAnonOff || localAnonOff" in prefs_js
    assert "let prefsSaveQueue = Promise.resolve();" in js
    assert "const merged = { ...res.prefs, ...local };" not in js


def test_preprocess_header_footer_controls_do_not_mutate_general_settings_inputs():
    js = (ROOT / "frontend" / "src" / "main.js").read_text(encoding="utf-8")

    match = re.search(r"function buildHeaderFooterRow\(\) \{(.*?)\n  \}", js, re.DOTALL)
    assert match, "buildHeaderFooterRow not found"
    body = match.group(1)

    assert "function getActiveHeaderFooterSettings" in js
    assert "function updateJobHeaderFooterDraft" in js
    assert "getActiveHeaderFooterSettings()" in body
    assert "$('#exclude-hf').checked = checked" not in body
    assert "$('#header-pct').value = String(value)" not in body
    assert "$('#footer-pct').value = String(value)" not in body


def test_hyphenated_line_join_option_is_exposed_for_default_and_job_settings():
    js = (ROOT / "frontend" / "src" / "main.js").read_text(encoding="utf-8")
    html = (ROOT / "frontend" / "index.html").read_text(encoding="utf-8")

    assert 'id="join-hyphenated-lines"' in html
    assert "joinHyphenatedLineBreaks" in js
    assert "$('#join-hyphenated-lines').addEventListener('change'" in js
    assert "makeInlineCheckbox('Unește despărțiri" in js
    assert "activeSettings.joinHyphenatedLineBreaks" in js


def test_preprocess_preview_auto_advances_from_page_progress_updates():
    js = (ROOT / "frontend" / "src" / "main.js").read_text(encoding="utf-8")

    assert "function applyPreprocessProgressUpdate" in js
    assert "u.processedUnits" in js
    assert "u.totalUnits" in js
    assert "u.currentPage" in js
    assert "applyPreprocessProgressUpdate(u, rowPath)" in js


def test_preprocess_region_edits_are_persisted_before_rerender_and_disable_follow_progress():
    js = (ROOT / "frontend" / "src" / "main.js").read_text(encoding="utf-8")

    assert "function persistActivePreprocessRegions" in js
    assert "stage.__persistPreprocessRegions" in js
    assert "persistActivePreprocessRegions();" in js
    assert "function markPreprocessUserInteraction" in js
    assert "inlinePreprocState.followProgress = false" in js
    assert "inlinePreprocState.followProgress === false" in js


def test_start_processing_requires_at_least_one_export_format():
    js = (ROOT / "frontend" / "src" / "main.js").read_text(encoding="utf-8")

    assert "if (formats.length === 0)" in js
    assert "Alege cel puțin un format de export" in js


def test_start_processing_runs_preflight_before_processing_state():
    js = (ROOT / "frontend" / "src" / "main.js").read_text(encoding="utf-8")

    preflight_pos = js.index("api.preflight_processing")
    processing_pos = js.index("isProcessing = true;", preflight_pos)

    assert preflight_pos < processing_pos
    assert "Preflight OCR" in js
    assert "function preflightIssueMessage" in js
    assert "preflight.issues || preflight.issue" in js


def test_settings_expose_diagnostics_panel():
    js = (ROOT / "frontend" / "src" / "main.js").read_text(encoding="utf-8")
    html = (ROOT / "frontend" / "index.html").read_text(encoding="utf-8")

    assert 'id="btn-diagnostics-refresh"' in html
    assert 'id="btn-diagnostics-export"' in html
    assert 'id="diagnostics-issues"' in html
    assert 'id="diagnostics-report"' in html
    assert "$('#btn-diagnostics-refresh').addEventListener('click', refreshDiagnostics)" in js
    assert "$('#btn-diagnostics-export').addEventListener('click', exportDiagnostics)" in js
    assert "async function refreshDiagnostics" in js
    assert "async function exportDiagnostics" in js
    assert "api.get_diagnostics" in js
    assert "api.pick_diagnostics_json_file" in js
    assert "api.export_diagnostics_file" in js
    assert "function renderDiagnosticsIssues" in js
    assert "lastDiagnosticsReport.issues" in js


def test_frontend_renders_v4_fast_engines_and_omits_vlm_panels():
    js = (ROOT / "frontend" / "src" / "main.js").read_text(encoding="utf-8")
    html = (ROOT / "frontend" / "index.html").read_text(encoding="utf-8")

    assert "api.get_product_info" in js
    assert "visibleEngineDefinitions(productInfo)" in js
    assert 'id="docling-ocr-backend"' in html
    assert 'id="chandra-options-row"' not in html
    assert 'id="vlm-options-row"' not in html
    assert '<option value="surya">' not in html
