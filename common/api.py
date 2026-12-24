"""
API pywebview — bridge între frontend JS și backend Python.
JS apelează window.pywebview.api.method() → ajunge aici.
"""

import os
import json
import importlib.util
import re
import subprocess
import sys
import threading
import urllib.request
from html import escape
from html.parser import HTMLParser
from datetime import datetime
from pathlib import Path
from queue import Empty, Queue

# pywebview e necesar doar pentru fereastra GUI și dialogurile de fișiere.
# Importul tolerant lasă testele și uneltele headless să importe api.py
# fără dependența de GUI instalată.
try:
    import webview
except ImportError:
    webview = None

from .batch_processor import (
    BatchProcessor,
    MsgComplete,
    MsgFileUpdate,
    MsgFilesDiscovered,
    Status,
    discover_files,
)
from .hot_folders import (
    discover_ready_files as _hot_discover_ready_files,
    load_config as _hot_load_config,
    load_state as _hot_load_state,
    mark_processed as _hot_mark_processed,
    save_config as _hot_save_config,
    signature as _hot_signature,
)
from .job_history import append_history as _job_append_history
from .job_history import clear_active_job as _job_clear_active
from .job_history import clear_history as _job_clear_history
from .job_history import find_job as _job_find
from .job_history import export_jobs_csv as _job_export_csv
from .job_history import export_jobs_json as _job_export_json
from .job_history import list_history as _job_list_history
from .job_history import new_job_id as _job_new_id
from .job_history import now_iso as _job_now
from .job_history import read_active_job as _job_read_active
from .job_history import write_active_job as _job_write_active
from .layout_templates import delete_layout_template as _delete_layout_template
from .layout_templates import import_layout_template as _import_layout_template
from .layout_templates import list_layout_templates as _list_layout_templates
from .ocr_engines import (
    ENGINE_ALIASES,
    ENGINE_LABELS,
    ENGINE_ORDER,
    IMAGE_EXTENSIONS,
    PDF_EXTENSIONS,
    canonical_engine_id,
    check_romanian_data,
    find_tesseract,
    list_tesseract_languages as _list_tesseract_languages,
    list_engines_fast,
    list_engines,
    normalize_settings_for_v4,
    os_native_info,
    os_native_platform_label,
    rapidocr_runtime_info,
    require_engine_allowed,
    resolve_docling_ocr_backend,
    _resolve_rapidocr_lang_rec,
)
from .preview_service import (
    get_page_count as _pv_get_page_count,
    render_page as _pv_render_page,
    render_preprocessing_preview as _pv_render_preprocessing_preview,
    render_thumbnail as _pv_render_thumbnail,
    render_thumbnails as _pv_render_thumbnails,
)
from .profiles import delete_profile as _delete_profile
from .profiles import list_profiles as _list_profiles
from .profiles import save_profile as _save_profile
from .runtime_paths import runtime_path, user_data_dir, write_json_atomic
from .searchable_pdf import output_path_for as _searchable_pdf_path_for
from .settings_security import strip_sensitive_settings
from .sidecar import read_sidecar
from .sidecar import write_sidecar
from .spell_corrector import add_user_word as _add_user_word
from .spell_corrector import load_user_words as _load_user_words
from .spell_corrector import remove_user_word as _remove_user_word

# ── Preferences persistence (Python-side, survives WebView localStorage clears) ──

_PREFS_LOCK = threading.RLock()
_MANUAL_SIDECAR_LOCKS_GUARD = threading.Lock()
_MANUAL_SIDECAR_LOCKS: dict[str, threading.RLock] = {}

def _prefs_path() -> Path:
    return runtime_path("prefs.json")

def _load_prefs() -> dict:
    p = _prefs_path()
    with _PREFS_LOCK:
        if not p.is_file():
            return {}
        try:
            prefs = json.loads(p.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise RuntimeError(f"Nu pot citi preferințele din {p}: {exc}") from exc
        if not isinstance(prefs, dict):
            raise RuntimeError(f"Preferințele din {p} nu sunt un obiect JSON")
        safe_prefs = strip_sensitive_settings(prefs)
        compatible_prefs, _ = normalize_settings_for_v4(safe_prefs)
        if compatible_prefs != prefs:
            # Migrare automată din versiuni vechi (chei API sau motoare VLM eliminate).
            write_json_atomic(p, compatible_prefs, sort_keys=False)
        return compatible_prefs

def _save_prefs(prefs: dict) -> dict:
    if not isinstance(prefs, dict):
        raise ValueError("Preferințele trebuie să fie un obiect JSON")
    p = _prefs_path()
    snapshot, _ = normalize_settings_for_v4(
        strip_sensitive_settings(prefs),
    )
    with _PREFS_LOCK:
        write_json_atomic(p, snapshot, sort_keys=False)
    return snapshot


def _manual_sidecar_path(source_path, suffix: str) -> Path:
    raw = str(source_path or "").strip()
    if not raw:
        raise ValueError("Calea fișierului sursă este goală")
    source = Path(raw)
    return source.with_suffix(source.suffix + suffix)


def _manual_sidecar_lock(path: Path) -> threading.RLock:
    key = str(path.expanduser().absolute())
    with _MANUAL_SIDECAR_LOCKS_GUARD:
        return _MANUAL_SIDECAR_LOCKS.setdefault(key, threading.RLock())


def _read_manual_sidecar(path: Path) -> dict:
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise RuntimeError(f"Nu pot citi sidecar-ul {path}: {exc}") from exc
    if not isinstance(data, dict):
        raise RuntimeError(f"Sidecar-ul {path} nu este un obiect JSON")
    return data


def _manual_page_key(page) -> str:
    try:
        value = int(page)
    except (TypeError, ValueError) as exc:
        raise ValueError("Numărul paginii este invalid") from exc
    if value <= 0:
        raise ValueError("Numărul paginii trebuie să fie pozitiv")
    return str(value)


def _save_manual_page_items(source_path, page, items, suffix: str, root_key: str) -> list:
    if not isinstance(items, list):
        raise ValueError("Zonele manuale trebuie să fie o listă")
    path = _manual_sidecar_path(source_path, suffix)
    page_key = _manual_page_key(page)
    with _manual_sidecar_lock(path):
        data = _read_manual_sidecar(path)
        pages = data.get(root_key, {})
        if not isinstance(pages, dict):
            raise RuntimeError(f"Câmpul `{root_key}` din {path} nu este un obiect")
        pages[page_key] = items
        data[root_key] = pages
        write_json_atomic(path, data, sort_keys=False)
    return items


def _load_manual_page_items(source_path, page, suffix: str, root_key: str) -> list:
    path = _manual_sidecar_path(source_path, suffix)
    page_key = _manual_page_key(page)
    with _manual_sidecar_lock(path):
        data = _read_manual_sidecar(path)
        pages = data.get(root_key, {})
        if not isinstance(pages, dict):
            raise RuntimeError(f"Câmpul `{root_key}` din {path} nu este un obiect")
        items = pages.get(page_key, [])
        if not isinstance(items, list):
            raise RuntimeError(f"Pagina {page_key} din {path} nu conține o listă")
        return items


_TESSDATA_FAST_BASE = "https://github.com/tesseract-ocr/tessdata_fast/raw/main"
_KNOWN_TESSERACT_LANGS = {
    "ron", "eng", "fra", "deu", "ita", "spa", "hun",
    "por", "nld", "pol", "ces", "slk", "ukr", "rus",
    "tur", "bul", "hrv", "srp", "ell", "lat",
}
_TESSERACT_LANG_CODE_RE = re.compile(r"^[a-z0-9_]+$", re.IGNORECASE)
_ENGINE_LABELS = dict(ENGINE_LABELS)
_ENGINE_ALIASES_API = dict(ENGINE_ALIASES)
_SUPPORTED_OUTPUT_FORMATS = {"txt", "docx", "pdf", "html", "md", "json"}

_RICH_TAG_RE = re.compile(r"</?(?:b|strong|i|em|u|span|br)(?:\s+[^>]*)?>", re.IGNORECASE)
_UNSAFE_TAG_RE = re.compile(r"<\s*/?\s*(?:script|style|iframe|object|embed)[^>]*>", re.IGNORECASE)
_EVENT_ATTR_RE = re.compile(r"\s+on[a-z]+\s*=\s*(['\"]).*?\1", re.IGNORECASE | re.DOTALL)


def _file_dialog_type(name: str):
    """Return the pywebview dialog enum, compatible with pywebview 5+."""
    try:
        return getattr(webview.FileDialog, name)
    except Exception:
        return getattr(webview, f"{name}_DIALOG")


def _sanitize_rich_html(value: str) -> str:
    """Keep only simple inline formatting produced by the preview editor."""
    class InlineParser(HTMLParser):
        allowed = {"b", "strong", "i", "em", "u", "span", "br"}

        def __init__(self):
            super().__init__(convert_charrefs=True)
            self.parts = []

        def handle_starttag(self, tag, attrs):
            if tag in self.allowed:
                rules = {
                    "font-weight": r"(?:normal|bold|[1-9]00)",
                    "font-style": r"(?:normal|italic|oblique)",
                    "text-decoration": r"(?:none|underline|line-through)(?:\s+(?:underline|line-through))*",
                    "font-size": r"\d+(?:\.\d+)?(?:px|pt|em|rem|%)",
                }
                styles = []
                for name, value in attrs:
                    if name != "style":
                        continue
                    for declaration in (value or "").split(";"):
                        key, _, val = declaration.partition(":")
                        key, val = key.strip().lower(), val.strip().lower()
                        if key in rules and re.fullmatch(rules[key], val):
                            styles.append(f"{key}: {val}")
                attr = f' style="{escape("; ".join(styles), quote=True)}"' if styles else ""
                self.parts.append(f"<{tag}{attr}>")

        def handle_endtag(self, tag):
            if tag in self.allowed and tag != "br":
                self.parts.append(f"</{tag}>")

        def handle_data(self, data):
            self.parts.append(escape(data, quote=False))

    parser = InlineParser()
    parser.feed(str(value or ""))
    parser.close()
    return "".join(parser.parts)


def _sanitize_rich_format(value) -> dict:
    raw = value if isinstance(value, dict) else {}
    style = str(raw.get("style") or "body")
    if style not in {"body", "heading1", "heading2", "quote"}:
        style = "body"
    align = str(raw.get("align") or "")
    if align not in {"", "left", "center", "right", "justify"}:
        align = ""
    font_size = str(raw.get("fontSize") or "")
    if font_size and not re.fullmatch(r"(?:10|11|12|14|16|18)pt", font_size):
        font_size = ""
    return {"style": style, "align": align, "fontSize": font_size}


def _tesseract_tessdata_dir(tesseract_path: str) -> Path:
    env = os.environ.get("TESSDATA_PREFIX")
    candidates: list[Path] = []
    if env:
        env_path = Path(env)
        candidates.extend([env_path, env_path / "tessdata"])
    exe_dir = Path(tesseract_path).resolve().parent
    candidates.extend([
        exe_dir / "tessdata",
        exe_dir.parent / "share" / "tessdata",
        exe_dir.parent / "share" / "tessdata_fast",
    ])
    for candidate in candidates:
        if candidate.exists() and candidate.is_dir():
            return candidate
    return exe_dir / "tessdata"


def _requested_tesseract_languages(languages) -> tuple[list[str], list[str]]:
    if isinstance(languages, str):
        raw_items = [p for p in re.split(r"[+,\s;]+", languages.strip()) if p.strip()]
    else:
        raw_items = [str(p) for p in (languages or []) if str(p).strip()]
    requested: list[str] = []
    invalid: list[str] = []
    for item in raw_items:
        code = item.strip().lower()
        if not code:
            continue
        if not _TESSERACT_LANG_CODE_RE.fullmatch(code):
            invalid.append(item.strip())
            continue
        if code not in requested:
            requested.append(code)
    return requested, invalid


def _diagnostic_issue(severity: str, component: str, title: str, detail: str, action: str) -> dict:
    return {
        "severity": severity,
        "component": component,
        "title": title,
        "detail": detail,
        "action": action,
    }


def _tesseract_missing_issue() -> dict:
    return _diagnostic_issue(
        "error",
        "Tesseract",
        "Tesseract nu este instalat",
        "Motorul Tesseract nu a fost găsit în PATH sau în locațiile standard.",
        "Instalează Tesseract OCR și adaugă executabilul în PATH, apoi repornește aplicația.",
    )


def _tesseract_missing_romanian_issue() -> dict:
    return _diagnostic_issue(
        "warning",
        "Tesseract",
        "Limba română lipsește din Tesseract",
        "Tesseract este instalat, dar raportul nu vede modelul `ron`.",
        "Descarcă ron.traineddata în folderul tessdata sau pornește un OCR cu limba română ca aplicația să încerce descărcarea automată.",
    )


def _tesseract_invalid_languages_issue(invalid: list[str]) -> dict:
    codes = "+".join(invalid)
    return _diagnostic_issue(
        "error",
        "Tesseract",
        "Coduri de limbă OCR invalide",
        f"Codurile Tesseract invalide sunt: {codes}.",
        "Folosește coduri Tesseract formate din litere/cifre/underscore, de exemplu ron+eng.",
    )


def _tesseract_missing_languages_issue(missing: list[str]) -> dict:
    files = ", ".join(f"{code}.traineddata" for code in missing)
    return _diagnostic_issue(
        "warning",
        "Tesseract",
        "Limbile OCR lipsesc local",
        f"Limbile cerute nu sunt instalate: {'+'.join(missing)}.",
        f"Permite descărcarea automată la pornirea OCR sau pune manual {files} în folderul tessdata.",
    )


_UNAVAILABLE_ENGINE_ISSUES = {
    "os_native": (
        "OS Native",
        "OCR nativ indisponibil",
        "Motorul OCR nativ al sistemului (Apple Vision pe macOS / Windows OCR pe Windows) nu a fost detectat.",
        "Pe macOS instalează pyobjc-framework-Vision / ocrmac; pe Windows asigură-te că rulezi Windows 10/11 cu PowerShell și un pachet de limbă OCR instalat.",
    ),
    "rapidocr": (
        "RapidOCR",
        "RapidOCR nu este disponibil",
        "Pachetul RapidOCR (sau backend-ul ONNX Runtime) nu a fost detectat în mediul Python curent.",
        "Instalează dependențele rapide: pip install rapidocr onnxruntime",
    ),
    "docling": (
        "Docling",
        "Docling nu este disponibil",
        "Pachetul Docling nu a fost detectat în mediul Python curent.",
        "Reinstalează aplicația sau instalează Docling în mediul ei Python (pip install docling).",
    ),
}


def _unavailable_engine_issue(engine: str) -> dict:
    values = _UNAVAILABLE_ENGINE_ISSUES.get(engine)
    if values:
        component, title, detail, action = values
        if engine == "os_native":
            component = os_native_platform_label()
        return _diagnostic_issue("warning", component, title, detail, action)
    label = _ENGINE_LABELS.get(engine, engine or "Motor OCR")
    return _diagnostic_issue(
        "error",
        label,
        f"{label} nu este disponibil",
        f"Motorul {label} nu a fost detectat pe acest sistem.",
        "Alege alt motor OCR sau instalează dependențele motorului selectat.",
    )


def _preflight_failure(issue: dict, error: str | None = None) -> dict:
    message = error or issue.get("title") or "Preflight OCR eșuat"
    return {"ok": False, "error": message, "issue": issue, "issues": [issue]}


def _module_available(name: str) -> bool:
    try:
        return importlib.util.find_spec(name) is not None
    except Exception:
        return False


def _python_capabilities() -> dict:
    """Optional Python deps that silently disable features when missing.

    cv2 → preprocesare imagini + detecție tabele; spylls + dicționare ro_RO →
    corecție ortografică. Codul degradează tăcut fără ele, deci utilizatorul
    trebuie avertizat explicit.
    """
    caps = {}
    try:
        import cv2  # noqa: F401
        caps["cv2"] = True
    except ImportError:
        caps["cv2"] = False
    try:
        import spylls.hunspell  # noqa: F401
        caps["spylls"] = True
    except ImportError:
        caps["spylls"] = False
    try:
        from .spell_corrector import DICT_DIR
        caps["ro_dictionaries"] = (
            (DICT_DIR / "ro_RO.dic").is_file() and (DICT_DIR / "ro_RO.aff").is_file()
        )
    except Exception:
        caps["ro_dictionaries"] = False
    return caps


def _capability_issues(caps: dict) -> list[dict]:
    issues: list[dict] = []
    if not caps.get("cv2"):
        issues.append(_diagnostic_issue(
            "warning",
            "OpenCV (cv2)",
            "Preprocesarea imaginilor și detecția tabelelor sunt dezactivate",
            "Modulul Python `opencv-python` nu este instalat în acest mediu.",
            "Instalează `opencv-python` (pip install opencv-python), altfel "
            "deskew/denoise/binarizare și detecția de tabele nu fac nimic.",
        ))
    if not caps.get("spylls"):
        issues.append(_diagnostic_issue(
            "warning",
            "Hunspell (spylls)",
            "Corecția ortografică este dezactivată",
            "Modulul Python `spylls` nu este instalat în acest mediu.",
            "Instalează `spylls` (pip install spylls), altfel opțiunea de "
            "corecție ortografică nu are efect.",
        ))
    elif not caps.get("ro_dictionaries"):
        issues.append(_diagnostic_issue(
            "warning",
            "Dicționare ro_RO",
            "Dicționarele Hunspell românești lipsesc",
            "Fișierele ro_RO.dic / ro_RO.aff nu au fost găsite.",
            "Reinstalează aplicația sau rulează ensure_dictionaries() din "
            "spell_corrector pentru a le descărca.",
        ))
    return issues


def _build_diagnostic_issues(report: dict) -> list[dict]:
    issues: list[dict] = []
    engines = report.get("engines", {}).get("available_fast") or {}
    tesseract = report.get("tesseract") or {}
    native_info = report.get("os_native") or {}
    rapid_info = report.get("rapidocr") or {}
    docling_backend = str(report.get("docling_ocr_backend") or "tesseract")

    issues.extend(_capability_issues(report.get("python_capabilities") or {}))

    if not tesseract.get("found"):
        issues.append(_tesseract_missing_issue())
    elif not tesseract.get("has_ron"):
        issues.append(_tesseract_missing_romanian_issue())

    for key in _UNAVAILABLE_ENGINE_ISSUES:
        if key in engines and not engines.get(key):
            issues.append(_unavailable_engine_issue(key))

    if engines.get("os_native") and native_info and not native_info.get("has_ron") and sys.platform == "win32":
        issues.append(_diagnostic_issue(
            "warning",
            os_native_platform_label(),
            "Pachetul de limbă română (ro-RO) nu este instalat în Windows OCR",
            f"Limbi detectate în Windows OCR: {', '.join(native_info.get('languages') or []) or '(niciuna)'}.",
            "Instalează limba Română din Windows Settings → Time & Language → Language & region pentru recunoaștere nativă cu diacritice.",
        ))

    if engines.get("rapidocr") and rapid_info.get("backend") == "torch":
        issues.append(_diagnostic_issue(
            "warning",
            "RapidOCR",
            "RapidOCR rulează pe backend Torch (PP-OCRv4, diacritice RO incomplete)",
            "Fără `onnxruntime`, RapidOCR folosește modelul vechi PP-OCRv4/v3 Latin care este mai lent pe CPU și omite `ă, ș, ț`.",
            "Instalează `onnxruntime` (pip install onnxruntime) pentru PP-OCRv5 Latin complet și rapid pe CPU.",
        ))

    if engines.get("docling") and docling_backend == "tesseract" and not tesseract.get("found"):
        issues.append(_diagnostic_issue(
            "warning",
            "Docling",
            "Docling are nevoie de un backend OCR local",
            "Docling este detectat, dar nu există nici RapidOCR, nici Tesseract instalat.",
            "Instalează `rapidocr onnxruntime` sau Tesseract ca Docling să poată procesa scanuri fără text.",
        ))

    return issues


def _open_with_default_app(path: str) -> bool:
    """Deschide un fișier cu aplicația default a OS-ului. Returnează True la succes."""
    if not path or not os.path.exists(path):
        return False
    try:
        if sys.platform == "win32":
            os.startfile(path)  # type: ignore[attr-defined]
        elif sys.platform == "darwin":
            subprocess.Popen(["open", path])
        else:
            subprocess.Popen(["xdg-open", path])
        return True
    except Exception as e:
        print(f"[open_file] {e}")
        return False


class Api:
    def __init__(self):
        self._processor: BatchProcessor | None = None
        self._queue: Queue = Queue()
        self._files: list[str] = []
        self._file_paths: list[str] = []       # absolute PDF source paths
        self._file_dest_bases: list[str] = []  # absolute dest base paths (no ext)
        self._file_statuses: list[dict] = []
        self._pending_updates: list[dict] = []
        self._phase = "idle"  # idle, discovered, processing, complete
        self._total = 0
        self._done = 0
        self._current_file = ""
        self._fatal_error = ""
        self._counts = {"completed": 0, "skipped": 0, "empty": 0, "failed": 0}
        self._lock = threading.Lock()
        # ── Window references ──
        # _main_window is used for file dialogs to avoid relying on
        # webview.windows[0] (which may not be the main window after we
        # add the preview window).
        self._main_window = None
        self._pending_preview_payload: dict | None = None
        self._preview_window = None
        self._preview_url: str | None = None
        self._quit_state: dict | None = None
        self._hot_stop = threading.Event()
        self._hot_thread: threading.Thread | None = None
        self._hot_status = {
            "running": False,
            "last_scan": "",
            "last_found": 0,
            "last_error": "",
            "current_batch": [],
        }
        self._current_job: dict | None = _job_read_active()
        self._cancel_requested = False

    def set_main_window(self, window):
        """Called from main.py after creating the main window."""
        self._main_window = window

    def get_product_info(self):
        native_label = os_native_platform_label()
        labels = dict(_ENGINE_LABELS)
        labels["os_native"] = native_label
        return {
            "id": "v4",
            "name": "BatchOCR",
            "version": "4.0.0",
            "appIdentifier": "eu.paperio.batchocr",
            "allowedEngines": list(ENGINE_ORDER),
            "engineLabels": labels,
            "osNativeLabel": native_label,
            "doclingBackend": resolve_docling_ocr_backend(),
        }

    # ── Tesseract ──

    def check_tesseract(self):
        try:
            path = find_tesseract()
        except Exception as e:
            print(f"[check_tesseract] find failed: {e}")
            return {"found": False, "has_ron": False, "error": str(e)}
        if not path:
            return {"found": False, "has_ron": False}
        try:
            has_ron = check_romanian_data(path)
        except Exception as e:
            print(f"[check_tesseract] language check failed: {e}")
            has_ron = False
        return {"found": True, "has_ron": has_ron, "path": path}

    def list_available_engines(self):
        """Returnează {engine_name: True/False} pentru UI — ce e instalat."""
        return list_engines()

    def list_available_engines_fast(self):
        """Fast, non-importing availability check used during UI startup."""
        return list_engines_fast()

    def compare_engines_on_page(
        self,
        source_path,
        page=1,
        engines=None,
        ocr_languages="ron+eng",
        preprocessing_options=None,
        docling_ocr_backend="auto",
        include_docling=False,
        rotation=0,
    ):
        """Rulează rapid motoarele disponibile pe o singură pagină pentru comparație side-by-side."""
        import tempfile
        import time
        from .ocr_engines import get_engine
        from .preview_service import render_page_image
        from .romanian_diacritics import normalize_cedillas

        src = Path(str(source_path or "").strip())
        if not src.is_file():
            return {"ok": False, "error": "Selectează mai întâi un fișier PDF sau imagine din listă."}

        try:
            page_no = max(1, int(page or 1))
        except (TypeError, ValueError):
            page_no = 1

        prep_opts = BatchProcessor._normalize_preprocessing_options(preprocessing_options)
        dpi = int(prep_opts.get("dpi", 300) or 300)

        if engines and isinstance(engines, (list, tuple)):
            target_engines = [canonical_engine_id(e) for e in engines if canonical_engine_id(e) in _ENGINE_LABELS]
        else:
            target_engines = ["os_native", "tesseract", "rapidocr"]
            if include_docling:
                target_engines.append("docling")
        if not target_engines:
            target_engines = ["os_native", "tesseract", "rapidocr"]

        avail = list_engines_fast()
        diacritics_chars = set("ăâîșțĂÂÎȘȚ")

        try:
            effective_rotation = float(rotation)
            duplex = prep_opts.get("duplex_rotate", "none")
            if (duplex == "even180" and page_no % 2 == 0) or (duplex == "odd180" and page_no % 2 == 1):
                effective_rotation += 180
            page_img = render_page_image(str(src), page_no, effective_rotation, dpi)
        except Exception as e:
            return {"ok": False, "error": f"Nu pot randa pagina {page_no}: {e}"}

        results: list[dict] = []
        with tempfile.TemporaryDirectory(prefix="batchocr_cmp_") as td:
            tmp_png = str(Path(td) / f"page_{page_no}.png")
            page_img.convert("RGB").save(tmp_png, format="PNG")

            for eng_id in target_engines:
                label = os_native_platform_label() if eng_id == "os_native" else _ENGINE_LABELS.get(eng_id, eng_id)
                if not avail.get(eng_id):
                    results.append({
                        "engine": eng_id,
                        "label": label,
                        "ok": False,
                        "error": "Motor indisponibil pe acest sistem",
                        "elapsed_ms": 0,
                        "chars": 0,
                        "words": 0,
                        "diacritics": 0,
                        "avg_confidence": None,
                        "text": "",
                    })
                    continue
                t0 = time.perf_counter()
                try:
                    inst = get_engine(
                        eng_id,
                        languages=ocr_languages or "ron+eng",
                        use_preprocessing=bool(prep_opts.get("enabled", False)),
                        preprocessing_options=prep_opts,
                        dpi=dpi,
                        ocr_backend=str(docling_ocr_backend or "auto"),
                    )
                    paged = inst.process_pdf_paged(tmp_png)
                    elapsed_ms = int(round((time.perf_counter() - t0) * 1000))
                    text = normalize_cedillas(str(getattr(paged, "text", "") or "").strip())
                    confs: list[float] = []
                    for pg in getattr(paged, "pages", None) or []:
                        for w in getattr(pg, "words", None) or []:
                            c = w.get("conf", w.get("confidence")) if isinstance(w, dict) else None
                            if isinstance(w, dict) and "conf" not in w and isinstance(c, (int, float)):
                                c = float(c) / 100.0
                            if isinstance(c, (int, float)) and 0.0 <= float(c) <= 1.0:
                                confs.append(float(c))
                        if not confs:
                            for p in getattr(pg, "paragraphs", None) or []:
                                c = p.get("conf") if isinstance(p, dict) else None
                                if isinstance(c, (int, float)) and 0.0 <= float(c) <= 1.0:
                                    confs.append(float(c))
                    avg_conf = round(sum(confs) / len(confs), 3) if confs else None
                    results.append({
                        "engine": eng_id,
                        "label": label,
                        "ok": True,
                        "error": "",
                        "elapsed_ms": elapsed_ms,
                        "chars": len(text),
                        "words": len(text.split()) if text else 0,
                        "diacritics": sum(1 for ch in text if ch in diacritics_chars),
                        "avg_confidence": avg_conf,
                        "text": text,
                    })
                except Exception as exc:
                    elapsed_ms = int(round((time.perf_counter() - t0) * 1000))
                    results.append({
                        "engine": eng_id,
                        "label": label,
                        "ok": False,
                        "error": str(exc),
                        "elapsed_ms": elapsed_ms,
                        "chars": 0,
                        "words": 0,
                        "diacritics": 0,
                        "avg_confidence": None,
                        "text": "",
                    })

        return {
            "ok": True,
            "source_path": str(src),
            "file_name": src.name,
            "page": page_no,
            "results": results,
        }

    def list_tesseract_languages(self):
        return _list_tesseract_languages()

    def ensure_tesseract_languages(self, languages):
        path = find_tesseract()
        if not path:
            return {"ok": False, "error": "Tesseract nu este instalat", "installed": [], "downloaded": []}
        requested, invalid = _requested_tesseract_languages(languages)
        if invalid:
            return {
                "ok": False,
                "error": f"Coduri Tesseract invalide: {'+'.join(invalid)}",
                "installed": [],
                "downloaded": [],
            }
        if not requested:
            return {"ok": False, "error": "Nu ai ales nicio limbă OCR", "installed": [], "downloaded": []}
        installed = set(_list_tesseract_languages(path))
        missing = [code for code in requested if code not in installed]
        if not missing:
            return {"ok": True, "installed": sorted(installed), "downloaded": [], "path": path}

        tessdata_dir = _tesseract_tessdata_dir(path)
        try:
            tessdata_dir.mkdir(parents=True, exist_ok=True)
        except Exception as e:
            return {
                "ok": False,
                "error": f"Nu pot scrie în tessdata: {tessdata_dir} ({e})",
                "installed": sorted(installed),
                "downloaded": [],
                "path": path,
            }

        downloaded: list[str] = []
        errors: list[str] = []
        for code in missing:
            dest = tessdata_dir / f"{code}.traineddata"
            url = f"{_TESSDATA_FAST_BASE}/{code}.traineddata"
            try:
                urllib.request.urlretrieve(url, dest)
                downloaded.append(code)
            except Exception as e:
                errors.append(f"{code}: {e}")
                try:
                    if dest.exists() and dest.stat().st_size == 0:
                        dest.unlink()
                except OSError:
                    pass

        installed = set(_list_tesseract_languages(path))
        return {
            "ok": not errors,
            "error": "; ".join(errors),
            "installed": sorted(installed),
            "downloaded": downloaded,
            "path": path,
            "tessdata": str(tessdata_dir),
        }

    def preflight_processing(self, request=None):
        try:
            payload = request if isinstance(request, dict) else {}
            warnings: list[dict] = []

            with self._lock:
                if self._phase not in ("idle", "complete"):
                    return {"ok": False, "error": "Există deja o procesare activă"}

            raw_formats = payload.get("outputFormats", payload.get("output_formats", []))
            if isinstance(raw_formats, str):
                formats = [raw_formats]
            else:
                formats = list(raw_formats or [])
            formats = [str(fmt).lower().strip() for fmt in formats if str(fmt).strip()]
            if not formats:
                return {"ok": False, "error": "Alege cel puțin un format de export"}
            invalid_formats = [fmt for fmt in formats if fmt not in _SUPPORTED_OUTPUT_FORMATS]
            if invalid_formats:
                return {
                    "ok": False,
                    "error": f"Formate de export invalide: {', '.join(invalid_formats)}",
                }

            anonymize = payload.get("anonymizeOptions", payload.get("anonymize_options", {}))
            if not isinstance(anonymize, dict):
                anonymize = {}
            if "pdf" in formats and bool(anonymize.get("enabled", False)):
                issue = _diagnostic_issue(
                    "warning",
                    "Anonimizare PDF",
                    "PDF-ul va fi rasterizat și redactat vizual",
                    "Datele detectate sunt arse în pixeli, iar stratul original al PDF-ului nu este copiat.",
                    "Verifică fiecare pagină înainte de distribuire; detectarea automată poate omite date personale.",
                )
                warnings.append({
                    "code": "anonymized_pdf_visual_redaction",
                    "message": issue["title"],
                    "issue": issue,
                })

            source_dirs = payload.get("sourceDirs", payload.get("source_dirs", [])) or []
            selected_paths = payload.get("fileSelection", payload.get("file_selection", [])) or []
            if not isinstance(source_dirs, list):
                source_dirs = [source_dirs]
            if not isinstance(selected_paths, list):
                selected_paths = [selected_paths]
            if not source_dirs and not selected_paths:
                return {"ok": False, "error": "Adaugă cel puțin o sursă înainte de OCR"}
            if not selected_paths:
                return {"ok": False, "error": "Bifează cel puțin un fișier înainte de OCR"}

            engine = str(payload.get("engineName") or payload.get("engine_name") or "tesseract").strip().lower()
            engine = canonical_engine_id(engine)
            try:
                engine = require_engine_allowed(engine)
            except ValueError as exc:
                issue = _diagnostic_issue(
                    "error",
                    "Motor OCR",
                    "Motor OCR indisponibil în v4",
                    str(exc),
                    "Alege OS Native, Tesseract, RapidOCR sau Docling.",
                )
                return _preflight_failure(issue, str(exc))

            try:
                available = list_engines_fast()
            except Exception as e:
                issue = _diagnostic_issue(
                    "error",
                    "Diagnostic",
                    "Nu pot verifica motoarele OCR",
                    str(e),
                    "Rulează panoul Diagnostic din Setări și verifică instalarea Python/dependențelor.",
                )
                return _preflight_failure(issue, f"Nu pot verifica motoarele OCR: {e}")
            if not bool(available.get(engine)):
                label = os_native_platform_label() if engine == "os_native" else _ENGINE_LABELS[engine]
                return _preflight_failure(_unavailable_engine_issue(engine), f"{label} nu este disponibil pe acest sistem")

            languages = payload.get("ocrLanguages", payload.get("ocr_languages", "ron+eng"))
            docling_backend = ""
            try:
                if engine == "docling":
                    docling_backend = resolve_docling_ocr_backend(
                        str(payload.get("doclingOcrBackend") or payload.get("docling_ocr_backend") or "auto"),
                        languages=languages,
                    )
                if engine == "rapidocr" or docling_backend == "rapidocr":
                    _resolve_rapidocr_lang_rec(languages)
            except ValueError as exc:
                issue = _diagnostic_issue(
                    "error", "Configurare OCR", "Combinație OCR indisponibilă",
                    str(exc), "Alege un motor și un backend care acceptă limbile selectate.",
                )
                return _preflight_failure(issue, str(exc))
            needs_tesseract = engine == "tesseract" or (engine == "docling" and docling_backend == "tesseract")

            if needs_tesseract:
                path = find_tesseract()
                if not path:
                    suffix = " Docling folosește Tesseract ca backend OCR." if engine == "docling" else ""
                    issue = _tesseract_missing_issue()
                    if engine == "docling":
                        issue = dict(issue)
                        issue["detail"] = f"{issue['detail']} Docling folosește Tesseract ca backend OCR."
                    return _preflight_failure(issue, f"Tesseract nu este instalat.{suffix}")

                requested, invalid = _requested_tesseract_languages(
                    payload.get("ocrLanguages", payload.get("ocr_languages", "ron+eng"))
                )
                if invalid:
                    issue = _tesseract_invalid_languages_issue(invalid)
                    return {
                        "ok": False,
                        "error": f"Coduri Tesseract invalide: {'+'.join(invalid)}",
                        "issue": issue,
                        "issues": [issue],
                    }
                if not requested:
                    issue = _diagnostic_issue(
                        "error",
                        "Tesseract",
                        "Nu ai ales nicio limbă OCR",
                        "Lista de limbi OCR este goală.",
                        "Alege cel puțin o limbă, de exemplu ron+eng.",
                    )
                    return _preflight_failure(issue, "Nu ai ales nicio limbă OCR")

                try:
                    installed = set(_list_tesseract_languages(path))
                except Exception as e:
                    issue = _diagnostic_issue(
                        "error",
                        "Tesseract",
                        "Nu pot lista limbile Tesseract instalate",
                        str(e),
                        "Verifică instalarea Tesseract și permisiunile folderului tessdata.",
                    )
                    return _preflight_failure(issue, f"Nu pot lista limbile Tesseract instalate: {e}")
                missing = [code for code in requested if code not in installed]
                if missing:
                    issue = _tesseract_missing_languages_issue(missing)
                    warnings.append({
                        "code": "missing_tesseract_languages",
                        "message": f"Limbile OCR lipsesc și vor fi descărcate înainte de procesare: {'+'.join(missing)}",
                        "missing_languages": missing,
                        "issue": issue,
                    })

            return {"ok": True, "warnings": warnings, "engine": engine}
        except Exception as e:
            return {"ok": False, "error": str(e)}

    def list_profiles(self):
        return _list_profiles()

    def save_profile(self, name, settings):
        try:
            return {
                "ok": True,
                "profiles": _save_profile(name, settings or {}),
            }
        except Exception as e:
            return {"ok": False, "error": str(e)}

    def delete_profile(self, name):
        try:
            return {
                "ok": True,
                "profiles": _delete_profile(name),
            }
        except Exception as e:
            return {"ok": False, "error": str(e)}

    def list_layout_templates(self):
        return {"ok": True, "templates": _list_layout_templates()}

    def delete_layout_template(self, template_id):
        try:
            templates = _delete_layout_template(template_id)
            return {"ok": True, "templates": templates}
        except Exception as e:
            return {"ok": False, "error": str(e)}

    def import_layout_template(self, path):
        try:
            imported = _import_layout_template(path)
            template_id = imported["template_id"]
            profile_name = imported["profile_name"]
            profile = {
                "engine": "tesseract",
                "ocrLanguages": "ron+eng",
                "inputKind": "both",
                "formats": ["txt", "docx"],
                "docxLevel": 2,
                "spell": True,
                "joinHyphenatedLineBreaks": True,
                "excludeHF": False,
                "headerPct": 4,
                "footerPct": 4,
                "overwrite": True,
                "pdfMode": "searchable",
                "pdfTextPolicy": "ocr",
                "pdfOptimize": "standard",
                "layoutTemplateId": template_id,
                "preprocess": {
                    "enabled": True,
                    "autoRotate": True,
                    "deskew": True,
                    "denoise": True,
                    "binarize": True,
                    "skipBlankPages": False,
                    "duplexRotate": "none",
                    "splitOnBlankPages": False,
                    "splitRanges": "",
                    "dpi": 300,
                },
            }
            profiles = _save_profile(profile_name, profile)
            return {
                "ok": True,
                "template_id": template_id,
                "profile_name": profile_name,
                "templates": imported["templates"],
                "profiles": profiles,
            }
        except Exception as e:
            return {"ok": False, "error": str(e)}

    def import_profile_file(self, path):
        try:
            src = Path(path)
            try:
                data = json.loads(src.read_text(encoding="utf-8"))
            except json.JSONDecodeError as e:
                return {"ok": False, "error": f"JSON invalid: {e}"}
            except OSError as e:
                return {"ok": False, "error": f"Nu pot citi profilul JSON: {e}"}

            if isinstance(data, dict) and all(
                key in data for key in ("template_id", "coordinate_system", "region_classes", "reading_order", "ocr_strategy")
            ):
                return self.import_layout_template(path)

            if not isinstance(data, dict):
                return {"ok": False, "error": "Profilul JSON trebuie să fie un obiect"}

            name = str(
                data.get("profileName")
                or data.get("profile_name")
                or data.get("name")
                or src.stem
                or ""
            ).strip()
            if not name:
                return {"ok": False, "error": "Profilul JSON nu are nume"}

            settings = data.get("settings")
            if not isinstance(settings, dict):
                settings = data.get("profile")
            if not isinstance(settings, dict):
                profile_keys = {
                    "engine", "ocrLanguages", "ocrLanguagesCustom", "inputKind", "scanAddPolicy",
                    "formats", "docxLevel", "spell", "restoreDiacritics", "joinHyphenatedLineBreaks",
                    "excludeHF", "removeDetectedHF", "headerPct", "footerPct",
                    "hfHeaderFirstOnly", "hfFooterFirstOnly", "overwrite",
                    "pdfMode", "pdfTextPolicy", "pdfOptimize", "layoutTemplateId",
                    "preprocess", "anonymize", "doclingOcrBackend",
                }
                if any(key in data for key in profile_keys):
                    settings = {
                        key: value
                        for key, value in data.items()
                        if key not in {"profileName", "profile_name", "name"}
                    }
            if not isinstance(settings, dict):
                return {"ok": False, "error": "Profilul JSON nu conține obiectul `settings`"}

            settings, normalizations = normalize_settings_for_v4(settings)
            profiles = _save_profile(name, settings)
            return {
                "ok": True,
                "profile_name": name,
                "profiles": profiles,
                "normalizations": normalizations,
            }
        except Exception as e:
            return {"ok": False, "error": str(e)}

    def export_profile_file(self, path, profile_name, settings):
        try:
            name = str(profile_name or "").strip()
            if not name:
                return {"ok": False, "error": "Profilul nu are nume"}
            if not isinstance(settings, dict):
                return {"ok": False, "error": "Setările profilului trebuie să fie un obiect"}

            target = Path(str(path or "").strip())
            if not str(target):
                return {"ok": False, "error": "Nu a fost aleasă calea de export"}
            if not target.suffix:
                target = target.with_suffix(".json")
            target.parent.mkdir(parents=True, exist_ok=True)
            payload = {
                "profileName": name,
                "settings": strip_sensitive_settings(settings),
            }
            target.write_text(
                json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
                encoding="utf-8",
            )
            return {"ok": True, "path": str(target), "profile_name": name}
        except Exception as e:
            return {"ok": False, "error": str(e)}

    def get_prefs(self):
        """Return saved UI preferences from Python-side prefs.json."""
        try:
            return {"ok": True, "prefs": _load_prefs()}
        except Exception as e:
            return {"ok": False, "error": str(e), "prefs": {}}

    def save_prefs(self, prefs):
        """Persist UI preferences to Python-side prefs.json."""
        try:
            payload = {} if prefs is None else prefs
            return {"ok": True, "prefs": _save_prefs(payload)}
        except Exception as e:
            return {"ok": False, "error": str(e)}

    def get_runtime_info(self):
        try:
            data_dir = user_data_dir()
            data_dir.mkdir(parents=True, exist_ok=True)
            return {
                "ok": True,
                "data_dir": str(data_dir),
                "paths": {
                    "prefs": str(runtime_path("prefs.json")),
                    "profiles": str(runtime_path("profiles.json")),
                    "layout_templates": str(runtime_path("layout_templates.json")),
                    "hot_folders": str(runtime_path("hot_folders.json")),
                    "job_history": str(runtime_path("job_history.json")),
                    "dictionaries": str(runtime_path("dictionaries")),
                },
            }
        except Exception as e:
            return {"ok": False, "error": str(e)}

    def open_runtime_data_dir(self):
        try:
            data_dir = user_data_dir()
            data_dir.mkdir(parents=True, exist_ok=True)
            if not _open_with_default_app(str(data_dir)):
                return {"ok": False, "error": f"Nu pot deschide folderul: {data_dir}", "path": str(data_dir)}
            return {"ok": True, "path": str(data_dir)}
        except Exception as e:
            return {"ok": False, "error": str(e)}

    def get_diagnostics(self):
        try:
            data_dir = user_data_dir()
            data_dir.mkdir(parents=True, exist_ok=True)
            try:
                engines = list_engines_fast()
            except Exception as e:
                engines = {"error": str(e)}

            tesseract_path = find_tesseract()
            tesseract = {
                "found": bool(tesseract_path),
                "path": tesseract_path or "",
                "languages": [],
                "has_ron": False,
            }
            if tesseract_path:
                try:
                    languages = _list_tesseract_languages(tesseract_path)
                    tesseract["languages"] = languages
                    tesseract["has_ron"] = "ron" in languages
                except Exception as e:
                    tesseract["error"] = str(e)

            try:
                native_status = os_native_info()
            except Exception as e:
                native_status = {"available": False, "label": os_native_platform_label(), "error": str(e)}

            try:
                rapid_status = rapidocr_runtime_info()
            except Exception as e:
                rapid_status = {"available": False, "error": str(e)}

            docling_backend = resolve_docling_ocr_backend()

            diagnostics = {
                "generated_at": datetime.now().isoformat(timespec="seconds"),
                "app": {
                    "version": "4.0.0",
                    "data_dir": str(data_dir),
                    "python": sys.executable,
                    "python_version": sys.version.split()[0],
                    "platform": sys.platform,
                    "frozen": bool(getattr(sys, "frozen", False)),
                },
                "engines": {
                    "available_fast": engines,
                },
                "os_native": native_status,
                "rapidocr": rapid_status,
                "docling_ocr_backend": docling_backend,
                "tesseract": tesseract,
                "python_capabilities": _python_capabilities(),
            }
            diagnostics["issues"] = _build_diagnostic_issues(diagnostics)
            return {"ok": True, "diagnostics": diagnostics}
        except Exception as e:
            return {"ok": False, "error": str(e)}

    def export_diagnostics_file(self, path, report=None):
        try:
            payload = report if isinstance(report, dict) else None
            if payload is None:
                res = self.get_diagnostics()
                if not res.get("ok"):
                    return res
                payload = res["diagnostics"]

            target = Path(str(path or "").strip())
            if not str(target):
                return {"ok": False, "error": "Nu a fost aleasă calea de export"}
            if not target.suffix:
                target = target.with_suffix(".json")
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(
                json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
                encoding="utf-8",
            )
            return {"ok": True, "path": str(target)}
        except Exception as e:
            return {"ok": False, "error": str(e)}

    def get_logs(self, lines=200):
        """Return last N lines from the batch error log."""
        import tempfile
        from .batch_processor import _LOG_PATH
        log_path = _LOG_PATH
        if not log_path.is_file():
            # Loguri scrise de versiuni anterioare, înainte de mutarea din temp.
            legacy = Path(tempfile.gettempdir()) / "batchocr_errors.log"
            if legacy.is_file():
                log_path = legacy
        try:
            if log_path.is_file():
                text = log_path.read_text(encoding="utf-8", errors="replace")
                all_lines = text.strip().splitlines()
                recent = all_lines[-max(1, int(lines)):]
                return {"ok": True, "log": "\n".join(recent), "path": str(log_path)}
            return {"ok": True, "log": "(log gol — nicio eroare înregistrată)", "path": str(log_path)}
        except Exception as e:
            return {"ok": False, "error": str(e)}

    def get_capabilities(self):
        """Verificare rapidă (fără detecție de engine-uri) a dependențelor
        opționale care dezactivează tăcut funcționalități — pentru avertizarea
        utilizatorului la pornire."""
        try:
            caps = _python_capabilities()
            return {"ok": True, "capabilities": caps, "issues": _capability_issues(caps)}
        except Exception as e:
            return {"ok": False, "error": str(e)}

    def open_logs_dir(self):
        """Deschide folderul de loguri în Finder/Explorer."""
        try:
            from .runtime_paths import logs_dir
            target = logs_dir()
            target.mkdir(parents=True, exist_ok=True)
            if not _open_with_default_app(str(target)):
                return {"ok": False, "error": f"Nu pot deschide folderul: {target}", "path": str(target)}
            return {"ok": True, "path": str(target)}
        except Exception as e:
            return {"ok": False, "error": str(e)}

    def add_user_dictionary_word(self, word):
        try:
            return _add_user_word(str(word or ""))
        except Exception as e:
            return {"ok": False, "error": str(e)}

    def remove_user_dictionary_word(self, word):
        try:
            return _remove_user_word(str(word or ""))
        except Exception as e:
            return {"ok": False, "error": str(e)}

    def list_user_dictionary_words(self):
        try:
            return {"ok": True, "words": sorted(_load_user_words())}
        except Exception as e:
            return {"ok": False, "error": str(e), "words": []}

    def suggest_spelling(self, word):
        """Hunspell suggestions for a word (right-click context menu)."""
        try:
            from .spell_corrector import suggest as _spell_suggest
            suggestions = _spell_suggest(str(word or ""))
            return {"ok": True, "suggestions": suggestions}
        except Exception as e:
            return {"ok": False, "error": str(e), "suggestions": []}

    def save_anon_boxes(self, path, page, boxes):
        """Save manual anonymization boxes for a source file page."""
        try:
            saved = _save_manual_page_items(
                path, page, boxes if boxes is not None else [],
                ".anonboxes.json", "anon_boxes",
            )
            return {"ok": True, "boxes": saved}
        except Exception as e:
            return {"ok": False, "error": str(e)}

    def load_anon_boxes(self, path, page):
        """Load manual anonymization boxes for a source file page."""
        try:
            return {
                "ok": True,
                "boxes": _load_manual_page_items(path, page, ".anonboxes.json", "anon_boxes"),
            }
        except Exception as e:
            return {"ok": False, "error": str(e), "boxes": []}

    def save_preprocess_regions(self, path, page, regions):
        """Save confirmed preprocessing regions for a source file page."""
        try:
            saved = _save_manual_page_items(
                path, page, regions if regions is not None else [],
                ".prepregions.json", "regions",
            )
            return {"ok": True, "regions": saved}
        except Exception as e:
            return {"ok": False, "error": str(e)}

    def load_preprocess_regions(self, path, page):
        """Load confirmed preprocessing regions for a source file page."""
        try:
            return {
                "ok": True,
                "regions": _load_manual_page_items(path, page, ".prepregions.json", "regions"),
            }
        except Exception as e:
            return {"ok": False, "error": str(e), "regions": []}

    # ── Hot folders ──

    def get_hot_folder_config(self):
        return _hot_load_config()

    def save_hot_folder_config(self, config):
        try:
            return {"ok": True, "config": _hot_save_config(config or {})}
        except Exception as e:
            return {"ok": False, "error": str(e)}

    def start_hot_folders(self, config=None):
        if config is not None:
            saved = _hot_save_config({**(config or {}), "enabled": True})
        else:
            cur = _hot_load_config()
            cur["enabled"] = True
            saved = _hot_save_config(cur)
        self._ensure_hot_thread()
        return {"ok": True, "config": saved, "status": self.get_hot_folder_status()}

    def stop_hot_folders(self):
        cfg = _hot_load_config()
        cfg["enabled"] = False
        saved = _hot_save_config(cfg)
        with self._lock:
            self._hot_status["running"] = False
        return {"ok": True, "config": saved, "status": self.get_hot_folder_status()}

    def get_hot_folder_status(self):
        cfg = _hot_load_config()
        self._ensure_hot_thread()
        with self._lock:
            status = dict(self._hot_status)
            status["enabled"] = bool(cfg.get("enabled"))
            status["folders"] = list(cfg.get("folders") or [])
            status["interval"] = cfg.get("interval")
            status["settleSeconds"] = cfg.get("settleSeconds")
            status["phase"] = self._phase
        return status

    def _ensure_hot_thread(self):
        with self._lock:
            if self._hot_thread and self._hot_thread.is_alive():
                return
            self._hot_stop.clear()
            self._hot_thread = threading.Thread(target=self._hot_folder_loop, daemon=True)
            self._hot_thread.start()

    def _hot_folder_loop(self):
        state = _hot_load_state()
        while not self._hot_stop.is_set():
            cfg = _hot_load_config()
            interval = int(cfg.get("interval", 10) or 10)
            if not cfg.get("enabled"):
                with self._lock:
                    self._hot_status["running"] = False
                self._hot_stop.wait(interval)
                continue

            with self._lock:
                busy = self._phase not in ("idle", "complete")
                self._hot_status["running"] = True
            if busy:
                self._hot_stop.wait(max(3, min(interval, 10)))
                continue

            try:
                ready = _hot_discover_ready_files(cfg, state)
                with self._lock:
                    self._hot_status["last_found"] = len(ready)
                    self._hot_status["last_error"] = ""
                    self._hot_status["last_scan"] = datetime.now().isoformat(timespec="seconds")
                if ready:
                    signatures = {path: _hot_signature(Path(path)) for path in ready}
                    with self._lock:
                        self._hot_status["current_batch"] = list(ready)
                    try:
                        started = self._start_hot_folder_batch(cfg, ready)
                        if not started or started.get("ok") is False:
                            raise RuntimeError((started or {}).get("error") or "Hot folder: jobul nu a pornit")
                        while not self._hot_stop.wait(0.5):
                            with self._lock:
                                if self._phase == "complete":
                                    break
                        if self._hot_stop.is_set():
                            continue
                        with self._lock:
                            successful = [
                                path for path, status in zip(self._file_paths, self._file_statuses)
                                if status.get("status") in {"completed", "skipped", "empty"}
                            ]
                        _hot_mark_processed(successful, state, signatures=signatures)
                    finally:
                        with self._lock:
                            self._hot_status["current_batch"] = []
            except Exception as e:
                with self._lock:
                    self._hot_status["last_error"] = str(e)
            self._hot_stop.wait(interval)

    def _start_hot_folder_batch(self, cfg: dict, ready_paths: list[str]) -> dict:
        settings = cfg.get("settings") or {}
        formats = settings.get("formats") or ["txt"]
        preprocess = settings.get("preprocess") or {}
        return self.start_processing(
            source_dirs=cfg.get("folders") or ready_paths,
            dest_dir=cfg.get("destDir") or "",
            spell_correction=bool(settings.get("spell", True)),
            output_formats=formats,
            docx_format_level=int(settings.get("docxLevel", 0) or 0),
            engine_name=settings.get("engine") or "tesseract",
            overwrite=bool(settings.get("overwrite", True)),
            exclude_header_footer=bool(settings.get("excludeHF", False)),
            header_pct=settings.get("headerPct", 4),
            footer_pct=settings.get("footerPct", 4),
            header_first_only=bool(settings.get("hfHeaderFirstOnly", False)),
            footer_first_only=bool(settings.get("hfFooterFirstOnly", False)),
            remove_detected_header_footer=bool(settings.get("removeDetectedHF", False)),
            input_kinds=["pdf", "image"] if settings.get("inputKind", "both") == "both" else [settings.get("inputKind", "pdf")],
            preview_state={},
            file_selection=ready_paths,
            pdf_output_mode=settings.get("pdfMode", "searchable"),
            pdf_text_policy=settings.get("pdfTextPolicy", "ocr"),
            pdf_optimize=settings.get("pdfOptimize", "standard"),
            preprocessing_options=preprocess,
            ocr_languages=settings.get("ocrLanguages", "ron+eng"),
            anonymize_options=settings.get("anonymize") or {},
            docling_ocr_backend=settings.get("doclingOcrBackend", "auto"),
            join_hyphenated_line_breaks=bool(settings.get("joinHyphenatedLineBreaks", True)),
            layout_template_id=settings.get("layoutTemplateId", ""),
            restore_diacritics=bool(settings.get("restoreDiacritics", False)),
        )

    # ── Deschidere fișier ──

    def open_file(self, index):
        """Deschide rezultatul OCR (docx preferat, apoi txt) pentru intrarea `index`.
        Dacă niciun rezultat nu există încă, deschide PDF-ul sursă."""
        with self._lock:
            dest_bases = list(self._file_dest_bases)
            sources = list(self._file_paths)

        if index < 0 or index >= len(dest_bases):
            return False

        from .md_json_writer import json_output_path_for as _json_output_path_for

        base = Path(dest_bases[index])
        for candidate in (
            _searchable_pdf_path_for(base),
            base.with_name(base.name + ".docx"),
            base.with_name(base.name + ".html"),
            base.with_name(base.name + ".md"),
            _json_output_path_for(base),
            base.with_name(base.name + ".txt"),
        ):
            if candidate.exists() and candidate.stat().st_size > 0:
                return _open_with_default_app(str(candidate))

        # Fallback la sursa PDF
        if index < len(sources):
            return _open_with_default_app(sources[index])
        return False

    # ── Folder / file picker ──

    def _get_main_window(self):
        """Resolve the main window: prefer the explicit ref set by main.py,
        else fall back to the first registered window. This avoids picking
        the (potentially hidden) preview window for file dialogs."""
        if self._main_window is not None:
            return self._main_window
        if not webview.windows:
            raise RuntimeError("Nu există nicio fereastră pywebview activă.")
        return webview.windows[0]

    def pick_folder(self, title="Alege folder"):
        try:
            window = self._get_main_window()
            try:
                window.restore()
                window.show()
            except Exception:
                pass
            result = window.create_file_dialog(
                _file_dialog_type("FOLDER"),
                directory="",
            )
            if result and len(result) > 0:
                return result[0]
        except Exception as e:
            print(f"[pick_folder] {e}")
        return None

    def pick_files(self, title="Alege fișiere"):
        """Deschide dialog cu selecție multiplă pentru PDF + imagini.
        Returnează listă de căi absolute (poate fi goală)."""
        try:
            window = self._get_main_window()
            try:
                window.restore()
                window.show()
            except Exception:
                pass
            result = window.create_file_dialog(
                _file_dialog_type("OPEN"),
                allow_multiple=True,
                file_types=(
                    "Documente (*.pdf;*.jpg;*.jpeg;*.png;*.tif;*.tiff;*.bmp;*.webp;*.gif)",
                    "PDF (*.pdf)",
                    "Imagini (*.jpg;*.jpeg;*.png;*.tif;*.tiff;*.bmp;*.webp;*.gif)",
                    "Toate fișierele (*.*)",
                ),
            )
            return list(result) if result else []
        except Exception as e:
            print(f"[pick_files] {e}")
            return []

    def pick_layout_template_file(self, title="Alege profil layout JSON"):
        try:
            window = self._get_main_window()
            try:
                window.restore()
                window.show()
            except Exception:
                pass
            result = window.create_file_dialog(
                _file_dialog_type("OPEN"),
                allow_multiple=False,
                file_types=(
                    "Profil layout JSON (*.json)",
                    "JSON (*.json)",
                    "Toate fișierele (*.*)",
                ),
            )
            if isinstance(result, (list, tuple)):
                return result[0] if result else None
            return result or None
        except Exception as e:
            print(f"[pick_layout_template_file] {e}")
            return None

    def pick_profile_json_file(self, title="Adaugă profil JSON"):
        try:
            window = self._get_main_window()
            try:
                window.restore()
                window.show()
            except Exception:
                pass
            result = window.create_file_dialog(
                _file_dialog_type("OPEN"),
                allow_multiple=False,
                file_types=(
                    "Profil BatchOCR JSON (*.json)",
                    "JSON (*.json)",
                    "Toate fișierele (*.*)",
                ),
            )
            if isinstance(result, (list, tuple)):
                return result[0] if result else None
            return result or None
        except Exception as e:
            print(f"[pick_profile_json_file] {e}")
            return None

    def pick_export_profile_json_file(self, suggested_name="profil_batchocr.json"):
        try:
            window = self._get_main_window()
            try:
                window.restore()
                window.show()
            except Exception:
                pass
            result = window.create_file_dialog(
                _file_dialog_type("SAVE"),
                save_filename=str(suggested_name or "profil_batchocr.json"),
                file_types=(
                    "Profil BatchOCR JSON (*.json)",
                    "JSON (*.json)",
                    "Toate fișierele (*.*)",
                ),
            )
            if isinstance(result, (list, tuple)):
                return result[0] if result else None
            return result or None
        except Exception as e:
            print(f"[pick_export_profile_json_file] {e}")
            return None

    def pick_diagnostics_json_file(self, suggested_name="batchocr_diagnostic.json"):
        try:
            window = self._get_main_window()
            try:
                window.restore()
                window.show()
            except Exception:
                pass
            result = window.create_file_dialog(
                _file_dialog_type("SAVE"),
                save_filename=str(suggested_name or "batchocr_diagnostic.json"),
                file_types=(
                    "Diagnostic BatchOCR JSON (*.json)",
                    "JSON (*.json)",
                    "Toate fișierele (*.*)",
                ),
            )
            if isinstance(result, (list, tuple)):
                return result[0] if result else None
            return result or None
        except Exception as e:
            print(f"[pick_diagnostics_json_file] {e}")
            return None

    # ── Preview ──

    def load_preview_state(self, path):
        from .preview_state import load_state
        try:
            return {"ok": True, **load_state(path)}
        except Exception as exc:
            return {"ok": False, "error": str(exc)}

    def save_preview_state(self, path, state):
        from .preview_state import save_state
        try:
            saved = save_state(path, state)
        except Exception as exc:
            return {"ok": False, "error": str(exc)}
        script = "window.__batchocrPreviewStateChanged && window.__batchocrPreviewStateChanged(" + json.dumps(str(path)) + "," + json.dumps(saved) + ")"
        for window in (self._main_window, self._preview_window):
            if window is not None:
                try:
                    window.evaluate_js(script)
                except Exception:
                    pass  # The next open/Start reloads the durable selection.
        return {"ok": True, "state": saved}

    def get_pdf_page_count(self, path):
        try:
            return _pv_get_page_count(path)
        except Exception as e:
            print(f"[get_pdf_page_count] {e}")
            return 0

    def render_thumbnails(self, path, rotations=None, dpi=40):
        # pywebview marshals dict keys as strings; coerce.
        rot = {int(k): int(v) for k, v in (rotations or {}).items()}
        return _pv_render_thumbnails(path, rot, int(dpi))

    def render_thumbnail(self, path, page, rotation=0, dpi=40):
        return _pv_render_thumbnail(path, int(page), int(rotation), int(dpi))

    def render_page(self, path, page, rotation=0, dpi=150):
        return _pv_render_page(path, int(page), int(rotation), int(dpi))

    def render_preprocessing_preview(self, path, page=1, rotation=0, dpi=150, preprocessing_options=None):
        try:
            return _pv_render_preprocessing_preview(
                path,
                int(page),
                int(rotation),
                int(dpi),
                preprocessing_options or {},
            )
        except Exception as e:
            print(f"[render_preprocessing_preview] {e}")
            return {"page": int(page), "error": str(e)}

    def set_preview_window(self, window, url):
        """Called from main.py at startup.

        `window` is normally None on Windows v2: preview windows are created
        lazily when the user asks for one. Pre-creating a hidden WebView2
        window proved fragile because preview.html can initialize before a
        payload exists and later reload/show is not reliable on every machine.
        """
        self._preview_window = window
        self._preview_url = url

    def set_quit_state(self, state: dict):
        """main.py shares a quit flag so preview close can mean hide vs destroy."""
        self._quit_state = state

    def open_preview_window(self, payload):
        """Open or reuse the native preview window with a new payload."""
        if not payload or not payload.get("path"):
            return
        if not self._preview_url:
            return

        self._pending_preview_payload = dict(payload)
        title = f"Preview — {payload.get('name', '')}"

        if self._preview_window is None:
            try:
                self._preview_window = webview.create_window(
                    title,
                    url=self._preview_url,
                    js_api=self,
                    width=1440,
                    height=810,
                    min_size=(800, 450),
                )
            except Exception as e:
                print(f"[open_preview_window] create_window failed: {e}")
                self._preview_window = None
                return

            def _on_preview_closing():
                if self._quit_state and self._quit_state.get("quitting"):
                    return True
                try:
                    self._preview_window.hide()
                except Exception:
                    pass
                return False

            try:
                self._preview_window.events.closing += _on_preview_closing
            except Exception:
                pass
            return

        # Update window title to reflect the file
        try:
            self._preview_window.set_title(title)
        except Exception:
            pass

        # Ensure it's visible and foregrounded
        try:
            self._preview_window.show()
        except Exception:
            pass

        # Prefer in-page mode switching. Reloading the same file:// URL is
        # unreliable on WebView2, while adding a query string can be treated as
        # part of the local filename and show "file not found".
        try:
            js = (
                "window.__batchocrOpenPreviewPayload"
                f" && window.__batchocrOpenPreviewPayload({json.dumps(self._pending_preview_payload)})"
            )
            self._preview_window.evaluate_js(js)
        except Exception as e:
            print(f"[open_preview_window] evaluate_js failed: {e}")

    def get_pending_preview_payload(self):
        """Called by preview-entry.js right after its window loads."""
        return self._pending_preview_payload or {}

    def update_preprocess_preview(self, preprocessing_options=None):
        """Push live preprocessing settings into an already-open preview window."""
        if self._preview_window is None:
            return {"ok": False, "active": False}
        payload = json.dumps(preprocessing_options or {})
        script = (
            "window.__batchocrUpdatePreprocessPreview"
            f" && window.__batchocrUpdatePreprocessPreview({payload})"
        )
        try:
            self._preview_window.evaluate_js(script)
            return {"ok": True, "active": True}
        except Exception as e:
            print(f"[update_preprocess_preview] failed: {e}")
            return {"ok": False, "active": False, "error": str(e)}

    def _resolve_dest_base(self, source_path: str, dest_dir: str = "") -> Path:
        """Returnează dest_base corect (FĂRĂ extensie) pentru `source_path`.

        Preferă maparea din sesiunea curentă (`_file_dest_bases`), care e
        autoritară și acoperă corect cazul în care sursa e un folder cu
        subfoldere nested — discover_files păstrează calea relativă completă.

        Fallback (înainte de Start sau pentru fișiere neînregistrate):
        derivare echivalentă cu ramura is_file() din discover_files.
        NB: fallback-ul NU poate reconstrui calea relativă pentru fișiere nested
        provenite dintr-un folder-sursă; după Start, maparea din sesiune acoperă
        corect acest caz.
        """
        with self._lock:
            paths = list(self._file_paths)
            bases = list(self._file_dest_bases)
        for p, b in zip(paths, bases):
            if p == source_path:
                return Path(b)
        src = Path(source_path)
        if not dest_dir:
            return src.with_suffix("")
        folder_name = src.parent.name or src.stem
        primary = Path(dest_dir) / folder_name / src.stem
        legacy = Path(dest_dir) / src.stem
        if legacy != primary and self._dest_base_has_any_output(legacy) and not self._dest_base_has_any_output(primary):
            return legacy
        return primary

    @staticmethod
    def _dest_base_has_any_output(dest_base: Path) -> bool:
        try:
            if read_sidecar(dest_base) is not None:
                return True
            for ext in ("txt", "docx", "html", "md", "structured.json"):
                candidate = dest_base.with_name(dest_base.name + f".{ext}")
                if candidate.exists() and candidate.stat().st_size > 0:
                    return True
            pdf = _searchable_pdf_path_for(dest_base)
            return pdf.exists() and pdf.stat().st_size > 0
        except Exception:
            return False

    def load_sidecar(self, source_path, dest_dir=""):
        """Load the OCR preview sidecar for a file. Returns dict sau None."""
        return read_sidecar(self._resolve_dest_base(source_path, dest_dir))

    def list_output_files(self, source_path, dest_dir=""):
        """For a source file + dest_dir, return available output formats.
        indicating which output formats exist (and have non-zero size)."""
        dest_base = self._resolve_dest_base(source_path, dest_dir)
        out = {}
        for ext in ("txt", "docx", "html", "md", "json"):
            suffix = ".structured.json" if ext == "json" else f".{ext}"
            candidate = dest_base.with_name(dest_base.name + suffix)
            out[ext] = candidate.exists() and candidate.stat().st_size > 0
        pdf = _searchable_pdf_path_for(dest_base)
        out["pdf"] = pdf.exists() and pdf.stat().st_size > 0
        return out

    def load_output_text(self, source_path, dest_dir=""):
        """Return generated OCR text for preview fallback when sidecar is missing."""
        dest_base = self._resolve_dest_base(source_path, dest_dir)

        sidecar = read_sidecar(dest_base)
        if sidecar and isinstance(sidecar.get("pages"), list):
            text = self._text_from_sidecar(sidecar)
            if text.strip():
                return {"ok": True, "source": "sidecar", "text": text}

        txt_path = dest_base.with_name(dest_base.name + ".txt")
        if txt_path.exists() and txt_path.stat().st_size > 0:
            try:
                return {"ok": True, "source": "txt", "text": txt_path.read_text(encoding="utf-8")}
            except UnicodeDecodeError:
                return {"ok": True, "source": "txt", "text": txt_path.read_text(encoding="utf-8", errors="replace")}

        docx_path = dest_base.with_name(dest_base.name + ".docx")
        if docx_path.exists() and docx_path.stat().st_size > 0:
            try:
                import re
                import zipfile
                import xml.etree.ElementTree as ET

                with zipfile.ZipFile(docx_path) as zf:
                    xml = zf.read("word/document.xml")
                root = ET.fromstring(xml)
                ns = {"w": "http://schemas.openxmlformats.org/wordprocessingml/2006/main"}
                paragraphs: list[str] = []
                for para in root.findall(".//w:p", ns):
                    parts = [node.text or "" for node in para.findall(".//w:t", ns)]
                    text = "".join(parts).strip()
                    if text:
                        paragraphs.append(text)
                text = "\n\n".join(paragraphs)
                text = re.sub(r"\n{3,}", "\n\n", text).strip()
                if text:
                    return {"ok": True, "source": "docx", "text": text}
            except Exception as e:
                print(f"[load_output_text] docx read failed: {e}")

        return {"ok": False, "error": "no OCR text output found", "text": ""}

    def open_output_file(self, source_path, dest_dir="", ext="txt"):
        """Open the OCR output file (txt|docx|pdf|html|md|json) for source_path with the default
        OS app. Returns True on success."""
        if ext not in ("txt", "docx", "pdf", "html", "md", "json"):
            return False
        dest_base = self._resolve_dest_base(source_path, dest_dir)
        if ext == "pdf":
            target = _searchable_pdf_path_for(dest_base)
        elif ext == "json":
            from .md_json_writer import json_output_path_for
            target = json_output_path_for(dest_base)
        else:
            target = dest_base.with_name(dest_base.name + f".{ext}")
        if not target.exists() or target.stat().st_size == 0:
            return False
        return _open_with_default_app(str(target))

    def save_ocr_corrections(self, source_path, dest_dir="", pages=None):
        dest_base = self._resolve_dest_base(source_path, dest_dir)
        with _manual_sidecar_lock(dest_base):
            try:
                return self._save_ocr_corrections(source_path, dest_dir, pages)
            except Exception as exc:
                return {"ok": False, "error": str(exc)}

    def _save_ocr_corrections(self, source_path, dest_dir="", pages=None):
        """Persist edited OCR paragraphs from preview.

        `pages` shape from JS:
            [{"page": 1, "paragraphs": [{"id": "...", "text": "..."}]}]

        Updates the sidecar and regenerates already-existing outputs. We do not
        create new formats here; the user's selected export formats decide what
        exists on disk.
        """
        dest_base = self._resolve_dest_base(source_path, dest_dir)
        sidecar = read_sidecar(dest_base)
        if not sidecar or not isinstance(sidecar.get("pages"), list):
            return {"ok": False, "error": "sidecar missing"}

        incoming = {}
        replacements = {}
        for page in pages or []:
            try:
                page_no = int(page.get("page"))
            except Exception:
                continue
            para_updates = {}
            for para in page.get("paragraphs") or []:
                pid = para.get("id")
                if not pid:
                    continue
                para_updates[str(pid)] = {
                    "text": str(para.get("text", "")),
                    "html": _sanitize_rich_html(str(para.get("html", ""))),
                    "format": _sanitize_rich_format(para.get("format")),
                }
            if page.get("replace_paragraphs"):
                replacement = page.get("paragraphs")
                if not isinstance(replacement, list) or any(not isinstance(p, dict) or not p.get("id") for p in replacement):
                    raise ValueError("Paragrafele înlocuitoare trebuie să aibă identificatori")
                if len(para_updates) != len(replacement):
                    raise ValueError("Identificatori de paragraf duplicați")
                replacements[page_no] = replacement
            if para_updates:
                incoming[page_no] = para_updates

        if not incoming and not replacements:
            return {"ok": False, "error": "no changes"}

        changed_pages: set[int] = set()
        for page in sidecar["pages"]:
            page_no = int(page.get("page", 0))
            if page_no in replacements:
                old = {str(p.get("id")): p for p in page.get("paragraphs") or []}
                updated = []
                for raw in replacements[page_no]:
                    pid = str(raw["id"])
                    para = dict(old.get(pid, {}))
                    para["id"] = pid
                    for key in ("bbox", "bbox_quad", "kind", "role"):
                        if key in raw:
                            para[key] = raw[key]
                    if "bbox" in raw and raw["bbox"] != old.get(pid, {}).get("bbox"):
                        if "bbox_quad" not in raw:
                            para.pop("bbox_quad", None)
                        if page.get("source_to_layout"):
                            from .geometry import transform_bbox
                            layout_size = (page.get("layout_width_px", 0), page.get("layout_height_px", 0))
                            clip_size = layout_size if all(float(v or 0) > 0 for v in layout_size) else None
                            para["layout_bbox"] = transform_bbox(para["bbox"], page["source_to_layout"], clip_size)
                        else:
                            para.pop("layout_bbox", None)
                    update = incoming[page_no][pid]
                    para.update(update)
                    if not para.get("html"):
                        para.pop("html", None)
                    updated.append(para)
                if page.get("paragraphs") != updated:
                    page["paragraphs"] = updated
                    page["words"] = []
                    changed_pages.add(page_no)
                continue
            updates = incoming.get(page_no)
            if not updates:
                continue
            changed = False
            for para in page.get("paragraphs") or []:
                pid = str(para.get("id", ""))
                if pid not in updates:
                    continue
                update = updates[pid]
                if (
                    para.get("text", "") != update["text"]
                    or para.get("html", "") != update["html"]
                    or para.get("format", {}) != update["format"]
                ):
                    para["text"] = update["text"]
                    if update["html"]:
                        para["html"] = update["html"]
                    else:
                        para.pop("html", None)
                    para["format"] = update["format"]
                    changed = True
            if changed:
                # Word-level text is no longer trustworthy after paragraph
                # editing. Preview falls back to paragraph-level display.
                page["words"] = []
                changed_pages.add(page_no)

        text = self._text_from_sidecar(sidecar)
        sidecar["full_text"] = text
        write_sidecar(dest_base, sidecar)
        written: list[str] = []
        errors: dict[str, str] = {}
        warnings: list[str] = []
        from .ocr_engines import PageOCR, PagedOCRResult
        paged = PagedOCRResult(
            text=text,
            pages=[PageOCR(
                page=int(p.get("page", i + 1)),
                original_page=int(p.get("original_page", p.get("page", i + 1))),
                rotation_applied=int(p.get("rotation_applied", 0)),
                geometry_transformed=bool(p.get("geometry_transformed", False)),
                geometry_mapped=bool(p.get("geometry_mapped", False)),
                layout_width_px=int(p.get("layout_width_px", 0)),
                layout_height_px=int(p.get("layout_height_px", 0)),
                source_to_layout=p.get("source_to_layout"),
                width_px=int(p.get("width_px", 0)),
                height_px=int(p.get("height_px", 0)),
                paragraphs=list(p.get("paragraphs") or []),
                words=list(p.get("words") or []),
            ) for i, p in enumerate(sidecar.get("pages") or [])],
        )

        txt_path = dest_base.with_name(dest_base.name + ".txt")
        if txt_path.exists():
            txt_path.write_text(text, encoding="utf-8")
            written.append("txt")

        docx_path = dest_base.with_name(dest_base.name + ".docx")
        if docx_path.exists():
            try:
                from . import docx_writer
                rich = self._rich_paragraphs_from_sidecar(sidecar)
                docx_settings = (sidecar.get("export_settings") or {}).get("docx") or {}
                level = docx_settings.get("level")
                if level == docx_writer.LEVEL_PLAIN:
                    docx_writer.write_plain(text, docx_path)
                elif any(p.get("html") or p.get("format", {}).get("style") != "body" or p.get("format", {}).get("align") or p.get("format", {}).get("fontSize") for p in rich):
                    docx_writer.write_rich_paragraphs(rich, docx_path)
                elif level == docx_writer.LEVEL_SIZES:
                    docx_writer.write_with_headings(text, docx_path)
                else:
                    docx_writer.write_with_lists(text, docx_path)
                if not docx_writer.docx_matches_text(docx_path, text):
                    docx_writer.write_plain(text, docx_path)
                    warnings.append("DOCX: formatarea editată modifica textul; am păstrat textul corectat în format simplu.")
                written.append("docx")
            except Exception as e:
                errors["docx"] = str(e)
                print(f"[save_ocr_corrections] docx rewrite failed: {e}")

        html_path = dest_base.with_name(dest_base.name + ".html")
        if html_path.exists():
            try:
                from . import html_writer
                html_writer.write_html(text, html_path, title=Path(source_path).name, paragraphs=self._rich_paragraphs_from_sidecar(sidecar))
                written.append("html")
            except Exception as e:
                errors["html"] = str(e)
                print(f"[save_ocr_corrections] html rewrite failed: {e}")

        md_path = dest_base.with_name(dest_base.name + ".md")
        if md_path.exists():
            try:
                from . import md_json_writer
                md_json_writer.write_markdown(text, md_path, title=Path(source_path).name, paged=paged)
                written.append("md")
            except Exception as e:
                errors["md"] = str(e)
                print(f"[save_ocr_corrections] md rewrite failed: {e}")

        from .md_json_writer import json_output_path_for as _json_output_path_for
        json_path = _json_output_path_for(dest_base)
        if json_path.exists():
            try:
                from . import md_json_writer
                md_json_writer.write_structured_json(
                    text,
                    json_path,
                    source_path=source_path,
                    engine=str(sidecar.get("engine") or ""),
                    languages=str(sidecar.get("languages") or ""),
                    paged=paged,
                )
                written.append("json")
            except Exception as e:
                errors["json"] = str(e)
                print(f"[save_ocr_corrections] json rewrite failed: {e}")

        pdf_path = _searchable_pdf_path_for(dest_base)
        if pdf_path.exists():
            try:
                from .searchable_pdf import write_searchable_pdf
                from .batch_processor import _build_working_pdf
                pdf_settings = (sidecar.get("export_settings") or {}).get("pdf")
                if not isinstance(pdf_settings, dict):
                    raise ValueError("PDF-ul existent nu are setările de export necesare regenerării sigure. Reprocesează sursa cu versiunea actuală.")
                transform = sidecar.get("source_transform") or {}
                source = str(sidecar.get("source_path") or source_path)
                signature = sidecar.get("source_signature")
                if signature:
                    st = Path(source).stat()
                    if signature != {"size": st.st_size, "mtime_ns": st.st_mtime_ns}:
                        raise ValueError("Fișierul sursă s-a modificat după OCR; reprocesează-l înainte de regenerarea PDF.")
                elif pdf_settings.get("visual_redaction"):
                    raise ValueError("Identitatea sursei pentru PDF-ul anonimizat nu poate fi verificată; reprocesează sursa.")
                working = source
                try:
                    working = _build_working_pdf(
                        source, transform.get("included_pages"),
                        {int(k): int(v) for k, v in (transform.get("rotations") or {}).items()},
                        dpi=int(sidecar.get("dpi") or 300),
                    )
                    redactions = sidecar.get("pdf_redaction_regions")
                    if redactions is not None:
                        redactions = {int(k): v for k, v in redactions.items()}
                    pdf_result = write_searchable_pdf(
                        working, pdf_path, paged, int(sidecar.get("dpi") or 300),
                        pdf_mode=pdf_settings.get("mode", "searchable"),
                        # Remove the original searchable text before inserting
                        # corrected paragraphs, including source PDFs with text.
                        text_policy="force_ocr",
                        optimize=pdf_settings.get("optimize", "standard"),
                        visual_redaction=bool(pdf_settings.get("visual_redaction")),
                        redaction_regions=redactions,
                    )
                    if pdf_result and pdf_result.get("warning"):
                        warnings.append(str(pdf_result["warning"]))
                finally:
                    if working != source:
                        Path(working).unlink(missing_ok=True)
                written.append("pdf")
            except Exception as e:
                errors["pdf"] = str(e)
                print(f"[save_ocr_corrections] searchable pdf rewrite failed: {e}")

        return {
            "ok": not errors, "saved": True,
            "changed": len(changed_pages), "outputs": written,
            "errors": errors,
            "warnings": warnings,
            "error": "; ".join(f"{key}: {value}" for key, value in errors.items()),
        }

    @staticmethod
    def _text_from_sidecar(sidecar: dict) -> str:
        page_texts: list[str] = []
        for page in sidecar.get("pages") or []:
            paragraphs = page.get("paragraphs") or []
            txt = "\n\n".join(
                str(p.get("text", "")).strip()
                for p in paragraphs
                if str(p.get("text", "")).strip()
            )
            if not txt and not paragraphs:
                txt = " ".join(str(w.get("text") or "").strip() for w in page.get("words") or []).strip()
            if txt:
                page_texts.append(txt)
        return "\n\n".join(page_texts)

    @staticmethod
    def _rich_paragraphs_from_sidecar(sidecar: dict) -> list[dict]:
        out: list[dict] = []
        for page in sidecar.get("pages") or []:
            for p in page.get("paragraphs") or []:
                text = str(p.get("text", "")).strip()
                if not text:
                    continue
                out.append({
                    "text": text,
                    "html": str(p.get("html", "")),
                    "format": _sanitize_rich_format(p.get("format")),
                })
        return out

    # ── Processing ──

    def scan_sources(self, source_dirs, dest_dir="", input_kinds=None):
        """Eager discovery for UI pre-Start. Returns list of dicts."""
        files = discover_files(source_dirs, dest_dir or None, input_kinds)
        out = []
        for f in files:
            ext = f.path.suffix.lower()
            if ext in PDF_EXTENSIONS:
                kind = "pdf"
            elif ext in IMAGE_EXTENSIONS:
                kind = "image"
            else:
                kind = "other"
            out.append({
                "path": str(f.path),
                "name": f.path.name,
                "rel": f.relative_path,
                "dest_base": str(f.dest_base),
                "kind": kind,
            })
        return out

    def list_job_history(self, limit=20):
        return _job_list_history(limit)

    def get_active_job(self):
        with self._lock:
            if self._phase not in ("idle", "complete") and self._current_job:
                return self._current_job
        return _job_read_active()

    def clear_job_history(self):
        try:
            _job_clear_history()
            return {"ok": True}
        except Exception as e:
            return {"ok": False, "error": str(e)}

    def export_job_history(self, fmt="json", dest_dir=""):
        try:
            fmt = str(fmt or "json").lower()
            target = None
            if dest_dir:
                folder = Path(str(dest_dir)).expanduser()
                stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
                target = folder / f"job_history_{stamp}.{fmt if fmt == 'csv' else 'json'}"
            if fmt == "csv":
                path = _job_export_csv(target)
            else:
                path = _job_export_json(target)
            return {"ok": True, "path": str(path), "format": fmt}
        except Exception as e:
            return {"ok": False, "error": str(e)}

    def retry_job(self, job_id, failed_only=True):
        job = _job_find(str(job_id or ""))
        if not job:
            return {"ok": False, "error": "job not found"}
        files = job.get("files") or []
        if failed_only:
            selected = [f for f in files if f.get("status") == "failed"]
        else:
            selected = [f for f in files if f.get("path")]
        paths = [str(f.get("path")) for f in selected if f.get("path")]
        if not paths:
            return {"ok": False, "error": "no files to retry", "count": 0}
        result = self._start_from_job(job, paths)
        if result and result.get("ok") is False:
            return result
        return {"ok": True, "count": len(paths)}

    def resume_active_job(self):
        job = _job_read_active()
        if not job:
            return {"ok": False, "error": "no active job"}
        terminal = {"completed", "skipped", "empty"}
        files = job.get("files") or []
        paths = [
            str(f.get("path"))
            for f in files
            if f.get("path") and str(f.get("status", "pending")) not in terminal
        ]
        if not paths:
            return {"ok": False, "error": "nothing to resume", "count": 0}
        result = self._start_from_job(job, paths)
        if result and result.get("ok") is False:
            return result
        return {"ok": True, "count": len(paths)}

    def _start_from_job(self, job: dict, paths: list[str]):
        settings = job.get("settings") or {}
        input_kinds = settings.get("inputKinds")
        if not input_kinds:
            input_kind = settings.get("inputKind", "both")
            input_kinds = ["pdf", "image"] if input_kind == "both" else [input_kind]
        return self.start_processing(
            source_dirs=job.get("source_dirs") or paths,
            dest_dir=job.get("dest_dir") or "",
            spell_correction=bool(settings.get("spell", True)),
            output_formats=settings.get("formats") or ["txt"],
            docx_format_level=int(settings.get("docxLevel", 0) or 0),
            engine_name=settings.get("engine") or "tesseract",
            overwrite=bool(settings.get("overwrite", True)),
            exclude_header_footer=bool(settings.get("excludeHF", False)),
            header_pct=settings.get("headerPct", 4),
            footer_pct=settings.get("footerPct", 4),
            header_first_only=bool(settings.get("hfHeaderFirstOnly", False)),
            footer_first_only=bool(settings.get("hfFooterFirstOnly", False)),
            remove_detected_header_footer=bool(settings.get("removeDetectedHF", False)),
            input_kinds=input_kinds,
            preview_state=settings.get("previewState") or {},
            file_selection=paths,
            pdf_output_mode=settings.get("pdfMode", "searchable"),
            pdf_text_policy=settings.get("pdfTextPolicy", "ocr"),
            pdf_optimize=settings.get("pdfOptimize", "standard"),
            preprocessing_options=settings.get("preprocess") or {},
            ocr_languages=settings.get("ocrLanguages", "ron+eng"),
            anonymize_options=settings.get("anonymize") or {},
            docling_ocr_backend=settings.get("doclingOcrBackend", "auto"),
            join_hyphenated_line_breaks=bool(settings.get("joinHyphenatedLineBreaks", True)),
            layout_template_id=settings.get("layoutTemplateId", ""),
            restore_diacritics=bool(settings.get("restoreDiacritics", False)),
        )

    def start_processing(
        self,
        source_dirs,
        dest_dir,
        spell_correction,
        output_formats=None,
        docx_format_level=0,
        engine_name="tesseract",
        overwrite=False,
        exclude_header_footer=False,
        header_pct=4,
        footer_pct=4,
        header_first_only=False,
        footer_first_only=False,
        input_kinds=None,
        preview_state=None,
        file_selection=None,
        pdf_output_mode="searchable",
        pdf_text_policy="ocr",
        pdf_optimize="standard",
        preprocessing_options=None,
        ocr_languages="ron+eng",
        anonymize_options=None,
        docling_ocr_backend="auto",
        remove_detected_header_footer=False,
        join_hyphenated_line_breaks=True,
        layout_template_id="",
        restore_diacritics=False,
    ):
        try:
            engine_name = require_engine_allowed(engine_name)
        except ValueError as exc:
            return {"ok": False, "error": str(exc)}

        formats = list(output_formats or ["txt"])
        source_dirs = [str(p) for p in (source_dirs or [])]
        selected_paths = [str(p) for p in (file_selection or [])]
        input_kinds = list(input_kinds or [])
        settings = {
            "spell": bool(spell_correction),
            "restoreDiacritics": bool(restore_diacritics),
            "formats": formats,
            "docxLevel": int(docx_format_level or 0),
            "engine": engine_name or "tesseract",
            "doclingOcrBackend": str(docling_ocr_backend or "auto"),
            "overwrite": bool(overwrite),
            "excludeHF": bool(exclude_header_footer),
            "headerPct": header_pct,
            "footerPct": footer_pct,
            "hfHeaderFirstOnly": bool(header_first_only),
            "hfFooterFirstOnly": bool(footer_first_only),
            "removeDetectedHF": bool(remove_detected_header_footer),
            "inputKinds": input_kinds,
            "pdfMode": pdf_output_mode,
            "pdfTextPolicy": pdf_text_policy,
            "pdfOptimize": pdf_optimize,
            "preprocess": preprocessing_options or {},
            "ocrLanguages": ocr_languages or "ron+eng",
            "anonymize": anonymize_options or {},
            "joinHyphenatedLineBreaks": bool(join_hyphenated_line_breaks),
            "layoutTemplateId": str(layout_template_id or ""),
            "previewState": preview_state or {},
        }
        with self._lock:
            if self._phase not in ("idle", "complete"):
                return {"ok": False, "error": "processing already running"}
            self._phase = "starting"
            self._processor = None
            self._files = []
            self._file_paths = []
            self._file_dest_bases = []
            self._file_statuses = []
            self._pending_updates = []
            self._total = 0
            self._done = 0
            self._current_file = ""
            self._fatal_error = ""
            self._counts = {"completed": 0, "skipped": 0, "empty": 0, "failed": 0}
            self._cancel_requested = False
            self._current_job = {
                "id": _job_new_id(),
                "status": "running",
                "started_at": _job_now(),
                "ended_at": "",
                "updated_at": _job_now(),
                "source_dirs": source_dirs,
                "dest_dir": dest_dir or "",
                "settings": settings,
                "selected_paths": selected_paths,
                "files": [],
                "total": 0,
                "done": 0,
                "counts": dict(self._counts),
            }
        try:
            _job_write_active(self._current_job)

            self._queue = Queue()
            # Convertește procentaje UI (0-30) la ratio 0-0.30; clamp defensiv
            def _clamp_pct(v):
                try:
                    v = float(v)
                except (TypeError, ValueError):
                    v = 4.0
                return max(0.0, min(30.0, v)) / 100.0

            self._processor = BatchProcessor(
                source_dirs=source_dirs,
                dest_dir=dest_dir,
                spell_correction=spell_correction,
                output_formats=formats,
                docx_format_level=docx_format_level,
                engine_name=engine_name,
                docling_ocr_backend=docling_ocr_backend,
                overwrite=overwrite,
                exclude_header_footer=exclude_header_footer,
                header_ratio=_clamp_pct(header_pct),
                footer_ratio=_clamp_pct(footer_pct),
                header_first_only=header_first_only,
                footer_first_only=footer_first_only,
                remove_detected_header_footer=remove_detected_header_footer,
                input_kinds=input_kinds,
                preview_state=preview_state or {},
                file_selection=selected_paths,
                pdf_output_mode=pdf_output_mode,
                pdf_text_policy=pdf_text_policy,
                pdf_optimize=pdf_optimize,
                preprocessing_options=preprocessing_options or {},
                ocr_languages=ocr_languages,
                anonymize_options=anonymize_options or {},
                join_hyphenated_line_breaks=join_hyphenated_line_breaks,
                layout_template_id=str(layout_template_id or ""),
                restore_diacritics=bool(restore_diacritics),
                queue=self._queue,
            )
            with self._lock:
                if self._cancel_requested:
                    self._processor.cancel()
            self._processor.run_in_thread()

            # Start drain thread
            t = threading.Thread(target=self._drain_queue, daemon=True)
            t.start()
            return {"ok": True, "job_id": self._current_job["id"] if self._current_job else ""}
        except Exception as exc:
            with self._lock:
                self._phase = "complete"
                self._current_file = str(exc)
                self._current_job = None
            try:
                _job_clear_active()
            except Exception:
                pass
            return {"ok": False, "error": str(exc)}

    def cancel_processing(self):
        with self._lock:
            self._cancel_requested = True
            if self._processor:
                self._processor.cancel()
        return {"ok": True}

    def get_status(self):
        """Polled by JS every 150ms."""
        with self._lock:
            result = {
                "phase": self._phase,
                "files": list(self._files),
                "file_paths": list(self._file_paths),
                "updates": list(self._pending_updates),
                "total": self._total,
                "done": self._done,
                "current_file": self._current_file,
                "counts": dict(self._counts),
            }
            # Clear pending updates after read
            if self._phase == "discovered":
                self._phase = "processing"
            self._pending_updates = []
            return result

    # ── Queue drain (runs in background thread) ──

    def _drain_queue(self):
        while True:
            try:
                msg = self._queue.get(timeout=0.5)
            except Empty:
                with self._lock:
                    if self._phase == "complete":
                        break
                continue

            with self._lock:
                if isinstance(msg, MsgFilesDiscovered):
                    self._files = [f.relative_path for f in msg.files]
                    self._file_paths = [str(f.path) for f in msg.files]
                    self._file_dest_bases = [str(f.dest_base) for f in msg.files]
                    self._total = len(msg.files)
                    self._file_statuses = [{"status": "pending"} for _ in msg.files]
                    if self._current_job is not None:
                        self._current_job["files"] = [
                            {
                                "index": i,
                                "path": str(f.path),
                                "name": f.relative_path,
                                "dest_base": str(f.dest_base),
                                "status": "pending",
                                "label": "",
                                "progress": 0,
                                "error": "",
                                "lines": 0,
                                "ended_at": "",
                            }
                            for i, f in enumerate(msg.files)
                        ]
                        self._current_job["total"] = self._total
                        self._current_job["done"] = self._done
                        self._current_job["counts"] = dict(self._counts)
                        self._current_job["updated_at"] = _job_now()
                        _job_write_active(self._current_job)
                    self._phase = "discovered"

                elif isinstance(msg, MsgFileUpdate):
                    if msg.index == -1:
                        self._current_file = msg.error
                        if msg.status == Status.FAILED:
                            self._fatal_error = msg.error
                        if self._current_job is not None:
                            self._current_job["current_file"] = msg.error
                            self._current_job["updated_at"] = _job_now()
                            _job_write_active(self._current_job)
                        continue

                    status_name = msg.status.name.lower()
                    label = str(getattr(msg, "label", "") or "").strip()
                    if msg.status == Status.COMPLETED:
                        label = label or "finalizat"
                    elif msg.status == Status.PROCESSING:
                        label = label or "procesare"
                    elif msg.status == Status.FAILED and msg.error:
                        label = label or msg.error[:50]
                    elif msg.status == Status.SKIPPED:
                        label = label or "există deja"
                    elif msg.status == Status.EMPTY:
                        label = label or "gol"

                    progress = None
                    raw_progress = getattr(msg, "progress", None)
                    if raw_progress is not None:
                        try:
                            progress = max(0, min(100, float(raw_progress)))
                        except (TypeError, ValueError):
                            progress = None

                    update = {
                        "index": msg.index,
                        "status": status_name,
                        "label": label,
                    }
                    if msg.error:
                        update["error"] = msg.error
                    if msg.lines:
                        update["lines"] = msg.lines
                    if progress is not None:
                        update["progress"] = progress
                    for attr, key in (
                        ("processed_units", "processedUnits"),
                        ("total_units", "totalUnits"),
                        ("current_page", "currentPage"),
                    ):
                        value = getattr(msg, attr, None)
                        if value is not None:
                            try:
                                update[key] = int(value)
                            except (TypeError, ValueError):
                                pass
                    self._pending_updates.append(update)
                    if 0 <= msg.index < len(self._file_statuses):
                        status_record = {
                            "status": status_name,
                            "label": label,
                            "error": msg.error,
                            "lines": msg.lines,
                        }
                        if progress is not None:
                            status_record["progress"] = progress
                        for attr, key in (
                            ("processed_units", "processedUnits"),
                            ("total_units", "totalUnits"),
                            ("current_page", "currentPage"),
                        ):
                            value = getattr(msg, attr, None)
                            if value is not None:
                                try:
                                    status_record[key] = int(value)
                                except (TypeError, ValueError):
                                    pass
                        self._file_statuses[msg.index] = status_record

                    # Count done
                    if status_name in ("completed", "skipped", "empty", "failed"):
                        self._done += 1
                        if status_name in self._counts:
                            self._counts[status_name] += 1
                        if self._current_job is not None:
                            files = self._current_job.get("files") or []
                            if 0 <= msg.index < len(files):
                                files[msg.index].update({
                                    "status": status_name,
                                    "label": label,
                                    "progress": progress if progress is not None else 100,
                                    "error": msg.error,
                                    "lines": msg.lines,
                                    "ended_at": _job_now(),
                                })
                            self._current_job["done"] = self._done
                            self._current_job["counts"] = dict(self._counts)
                            self._current_job["updated_at"] = _job_now()
                            _job_write_active(self._current_job)
                    elif self._current_job is not None:
                        files = self._current_job.get("files") or []
                        if 0 <= msg.index < len(files):
                            files[msg.index].update({
                                "status": status_name,
                                "label": label,
                                "progress": progress if progress is not None else files[msg.index].get("progress", 0),
                                "error": msg.error,
                                "lines": msg.lines,
                            })
                        self._current_job["updated_at"] = _job_now()
                        _job_write_active(self._current_job)

                elif isinstance(msg, MsgComplete):
                    self._phase = "complete"
                    if self._current_job is not None:
                        status = "cancelled" if self._cancel_requested else "complete"
                        if self._fatal_error or (self._total == 0 and self._current_file):
                            status = "failed"
                        self._current_job["status"] = status
                        self._current_job["ended_at"] = _job_now()
                        self._current_job["updated_at"] = self._current_job["ended_at"]
                        self._current_job["done"] = self._done
                        self._current_job["total"] = self._total
                        self._current_job["counts"] = dict(self._counts)
                        if self._current_file:
                            self._current_job["current_file"] = self._current_file
                        _job_append_history(self._current_job)
                        _job_clear_active()
                        self._current_job = None
                    self._cancel_requested = False
                    break
