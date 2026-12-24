"""
Abstracție peste motoare OCR rapide (BatchOCR v4):
  - OSNativeEngine (Apple Vision pe macOS / Windows WinRT OCR pe Windows — instant, 0 MB modele)
  - TesseractEngine (default clasic, paralelizat pe pagini/fișiere, excelent pentru română)
  - RapidOCREngine (PP-OCRv5 Latin pe ONNX Runtime — rapid pe CPU, robust pe scanuri slabe)
  - DoclingEngine (structură documente & tabele, cu backend OCR rapid: Apple Vision / RapidOCR / Tesseract)

Interfață comună:
  engine.process_pdf(path)              -> str
  engine.process_pdf_structured(path)   -> list[(para_text, avg_height_px)]
  engine.process_pdf_paged(path, ...)   -> PagedOCRResult
  engine.available                      -> bool
"""

from __future__ import annotations

import copy
import os
import re
import shutil
import subprocess
import sys
import threading
import json
import importlib.util
from contextlib import contextmanager
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
import tempfile
import traceback
import logging
import inspect

from .reading_order import order_layout_items
from .runtime_paths import APP_DATA_DIR_NAME
from .runtime_paths import logs_dir as _runtime_logs_dir

ENGINE_ORDER: tuple[str, ...] = ("os_native", "tesseract", "rapidocr", "docling")
ENGINE_LABELS: dict[str, str] = {
    "os_native": "OS Native",
    "tesseract": "Tesseract",
    "rapidocr": "RapidOCR",
    "docling": "Docling",
}
ENGINE_ALIASES: dict[str, str] = {
    "native": "os_native",
    "os-native": "os_native",
    "osnative": "os_native",
    "apple_vision": "os_native",
    "apple-vision": "os_native",
    "vision": "os_native",
    "ocrmac": "os_native",
    "winrt": "os_native",
    "windows_ocr": "os_native",
    "windows-ocr": "os_native",
    "rapid_ocr": "rapidocr",
    "rapid-ocr": "rapidocr",
    "ppocrv5": "rapidocr",
    "pp-ocrv5": "rapidocr",
}
_REMOVED_V3_ENGINES: dict[str, str] = {
    "surya": "Surya",
    "chandra": "Chandra",
    "chandra2": "Chandra OCR 2",
    "chandra2ocr": "Chandra OCR 2",
    "chandra_ocr_2": "Chandra OCR 2",
    "dots_mocr": "dots.mocr",
    "dots-mocr": "dots.mocr",
    "dots.mocr": "dots.mocr",
    "paddleocr_vl": "PaddleOCR-VL",
    "paddleocr-vl": "PaddleOCR-VL",
}


def canonical_engine_id(value: str) -> str:
    key = str(value or "").strip().lower()
    return ENGINE_ALIASES.get(key, key)


def require_engine_allowed(value: str) -> str:
    engine = canonical_engine_id(value)
    if engine not in ENGINE_LABELS:
        if engine in _REMOVED_V3_ENGINES:
            raise ValueError(
                f"Motorul {_REMOVED_V3_ENGINES[engine]} nu este inclus în BatchOCR v4 "
                "(ediție rapidă fără modele VLM mari). Alege OS Native, Tesseract, RapidOCR sau Docling."
            )
        raise ValueError(f"Motor OCR necunoscut: {value}")
    return engine


def normalize_settings_for_v4(settings: dict) -> tuple[dict, list[str]]:
    normalized = copy.deepcopy(settings if isinstance(settings, dict) else {})
    notices: list[str] = []
    if "engine" in normalized:
        raw_engine = str(normalized.get("engine", "tesseract") or "tesseract")
        engine = canonical_engine_id(raw_engine)
        if engine not in ENGINE_LABELS:
            old_label = _REMOVED_V3_ENGINES.get(engine, raw_engine)
            normalized["engine"] = "tesseract"
            notices.append(
                f"Motorul {old_label} nu este inclus în BatchOCR v4; a fost înlocuit cu Tesseract."
            )
        else:
            normalized["engine"] = engine
    if normalized.get("autoHandwriting"):
        notices.append(
            "Detectarea automată a scrisului de mână (VLM) nu este inclusă în BatchOCR v4 și a fost dezactivată."
        )
    if "autoHandwriting" in normalized:
        normalized["autoHandwriting"] = False
    normalized.pop("chandra", None)
    normalized.pop("vlm", None)
    return normalized, notices


# Pe Windows, sys.stdout/stderr pot fi cp1252 (locale-default) când rulăm ca
# PyInstaller .exe sau în consolă legacy. Orice `print()` cu diacritice
# („Rulează", „pagină") aruncă UnicodeEncodeError. Reconfigurăm la UTF-8 cu
# errors='replace' — dacă stream-ul e None (windowed build) sau nu suportă
# reconfigure (PyInstaller wrappers vechi), ignorăm silent.
for _stream in (sys.stdout, sys.stderr):
    try:
        if _stream is not None and hasattr(_stream, "reconfigure"):
            _stream.reconfigure(encoding="utf-8", errors="replace")
    except (AttributeError, OSError, ValueError):
        pass


def _path_is_writable(path: str | os.PathLike[str] | None) -> bool:
    if not path:
        return False
    try:
        folder = Path(path).expanduser()
        folder.mkdir(parents=True, exist_ok=True)
        probe = folder / ".batchocr_write_test"
        probe.write_text("ok", encoding="utf-8")
        probe.unlink(missing_ok=True)
        return True
    except Exception:
        return False


def _set_cache_env(var_name: str, path: Path) -> None:
    current = os.environ.get(var_name)
    if current and _path_is_writable(current):
        return
    # Runs at import time — a read-only home must not crash the whole module.
    try:
        path.mkdir(parents=True, exist_ok=True)
    except OSError:
        return
    os.environ[var_name] = str(path)


def _default_cache_base() -> Path:
    data_dir_name = APP_DATA_DIR_NAME
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Caches" / data_dir_name
    if os.name == "nt":
        base = os.environ.get("LOCALAPPDATA") or os.environ.get("APPDATA")
        if base:
            return Path(base) / data_dir_name / "Cache"
        return Path.home() / "AppData" / "Local" / data_dir_name / "Cache"
    xdg = os.environ.get("XDG_CACHE_HOME")
    if xdg:
        return Path(xdg) / data_dir_name
    return Path.home() / ".cache" / data_dir_name


def _configure_user_model_caches() -> None:
    """Keep model downloads out of root-owned installer caches and app bundles."""
    base = Path(os.environ.get("BATCHOCR_CACHE_DIR") or _default_cache_base())
    _set_cache_env("BATCHOCR_CACHE_DIR", base)
    _set_cache_env("HF_HOME", base / "huggingface")
    _set_cache_env("HUGGINGFACE_HUB_CACHE", base / "huggingface" / "hub")
    _set_cache_env("TRANSFORMERS_CACHE", base / "huggingface" / "transformers")
    _set_cache_env("DOCLING_CACHE_DIR", base / "docling")
    _set_cache_env("XDG_CACHE_HOME", base / "xdg")
    os.environ.setdefault("DISABLE_TQDM", "true")


_configure_user_model_caches()


_DEVNULL_STREAMS = []


def _ensure_writable_standard_streams() -> None:
    """PyInstaller windowed builds can expose broken stdout/stderr handles."""
    for name in ("stdout", "stderr"):
        stream = getattr(sys, name, None)
        try:
            if stream is not None:
                stream.write("")
                stream.flush()
                continue
        except Exception:
            pass
        try:
            replacement = open(os.devnull, "w", encoding="utf-8", errors="replace")
            setattr(sys, name, replacement)
            _DEVNULL_STREAMS.append(replacement)
        except Exception:
            pass


def _install_windows_no_console_subprocess_patch() -> None:
    """Hide transient console windows for OCR subprocesses on Windows.

    pytesseract and Docling can spawn `tesseract.exe` via subprocess. In a
    PyInstaller windowed app, those child console programs may briefly flash a
    cmd window. This patch keeps subprocess behavior unchanged except for
    adding CREATE_NO_WINDOW / SW_HIDE when the caller did not explicitly set
    startup options.
    """
    if sys.platform != "win32":
        return
    if getattr(subprocess.Popen, "_batchocr_no_console", False):
        return

    _orig_popen = subprocess.Popen

    class _PopenNoConsole(_orig_popen):
        def __init__(self, *args, **kwargs):
            kwargs["creationflags"] = kwargs.get("creationflags", 0) | subprocess.CREATE_NO_WINDOW
            si = kwargs.get("startupinfo")
            if si is None:
                si = subprocess.STARTUPINFO()
                kwargs["startupinfo"] = si
            si.dwFlags |= subprocess.STARTF_USESHOWWINDOW
            si.wShowWindow = subprocess.SW_HIDE
            super().__init__(*args, **kwargs)

    _PopenNoConsole._batchocr_no_console = True  # type: ignore[attr-defined]
    subprocess.Popen = _PopenNoConsole  # type: ignore[assignment]


_install_windows_no_console_subprocess_patch()


_STDERR_SUPPRESS_LOCK = threading.Lock()
_DOCLING_OSD_PATCHED = False


@contextmanager
def _suppress_native_stderr():
    """Temporarily silence native stderr noise from OCR/image libraries.

    Some dependencies write libjpeg/Tesseract diagnostics straight to file
    descriptor 2, bypassing Python logging and warnings. We use this only
    around known-noisy Docling conversion calls; Python exceptions still raise.
    """
    with _STDERR_SUPPRESS_LOCK:
        old_fd = None
        devnull = None
        try:
            old_fd = os.dup(2)
            devnull = open(os.devnull, "w")
            os.dup2(devnull.fileno(), 2)
        except OSError:
            try:
                if old_fd is not None:
                    os.close(old_fd)
            except OSError:
                pass
            try:
                if devnull is not None:
                    devnull.close()
            except Exception:
                pass
            yield
            return
        try:
            yield
        finally:
            try:
                if old_fd is not None:
                    os.dup2(old_fd, 2)
            finally:
                try:
                    if old_fd is not None:
                        os.close(old_fd)
                except OSError:
                    pass
                try:
                    devnull.close()
                except Exception:
                    pass


def _quiet_docling_tesseract_logs() -> None:
    """Docling logs Tesseract OSD failures as errors on sparse pages.

    BatchOCR passes explicit OCR languages, so Docling's OSD pass is
    not needed for language detection. Skipping it removes repeated console
    noise and avoids wasting a subprocess per OCR rectangle.
    """
    global _DOCLING_OSD_PATCHED
    logging.getLogger("docling.models.stages.ocr.tesseract_ocr_cli_model").setLevel(logging.CRITICAL)
    logging.getLogger("docling.models.stages.ocr.tesseract_ocr_model").setLevel(logging.CRITICAL)
    if _DOCLING_OSD_PATCHED:
        return
    try:
        from docling.models.stages.ocr import tesseract_ocr_cli_model as tess_cli

        def _batchocr_skip_osd(self, ifilename):  # noqa: ARG001
            raise subprocess.CalledProcessError(
                returncode=1,
                cmd=[self.options.tesseract_cmd, "--psm", "0"],
                stderr=b"BatchOCR skipped Docling OSD",
            )

        tess_cli.TesseractOcrCliModel._perform_osd = _batchocr_skip_osd
        _DOCLING_OSD_PATCHED = True
    except Exception:
        pass

_BATCHOCR_ERROR_LOG_PATH = _runtime_logs_dir() / "batchocr_errors.log"


def _log_engine_error(context: str, exc: BaseException) -> None:
    """Append engine-level recoverable failures to the shared error log."""
    timestamp = datetime.now().isoformat(timespec="seconds")
    try:
        _BATCHOCR_ERROR_LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
        with open(_BATCHOCR_ERROR_LOG_PATH, "a", encoding="utf-8") as f:
            f.write(f"\n===== {timestamp} | {context} =====\n")
            f.write(traceback.format_exc() + "\n")
    except Exception:
        pass


import fitz  # PyMuPDF

from .preprocessing import is_blank_page, preprocess_for_ocr


# Extensii imagine acceptate ca input direct (nu PDF). TIFF multi-frame
# (tif/tiff) e decodat cu toate paginile. HEIC/HEIF necesită pillow-heif,
# deci nu e inclus aici (Pillow vanilla nu știe).
IMAGE_EXTENSIONS = {".jpg", ".jpeg", ".png", ".tif", ".tiff", ".bmp", ".webp", ".gif"}
PDF_EXTENSIONS = {".pdf"}
SUPPORTED_INPUT_EXTS = IMAGE_EXTENSIONS | PDF_EXTENSIONS

# Marginile geometrice pentru header/footer exclusion — configurabile separat.
# Default 4% top + 4% bottom = ~1.2cm pe A4 la 300DPI. User-ul le poate seta
# individual prin UI (inputuri 0-30%). Aplicat doar dacă checkbox-ul e bifat.
DEFAULT_HEADER_RATIO = 0.04
DEFAULT_FOOTER_RATIO = 0.04


def _should_skip_blank_page(img, skip_blank_pages: bool) -> bool:
    return bool(skip_blank_pages) and is_blank_page(img)

# Label-uri de layout care indică header/footer, agregate între toate enginesle
# (Docling: page_header/page_footer; Surya: Page-header/Page-footer;
# Chandra: Page-Header/Page-Footer). Normalizate lowercase cu „_" înlocuit.
HEADER_FOOTER_LABELS = {
    "page_header", "page-header", "pageheader",
    "page_footer", "page-footer", "pagefooter",
    "header", "footer", "footnote",
}

DEFAULT_OCR_LANGUAGES = ("ron", "eng")

_TESSERACT_LANGUAGE_ALIASES = {
    "ro": "ron",
    "romanian": "ron",
    "romana": "ron",
    "română": "ron",
    "rou": "ron",
    "en": "eng",
    "english": "eng",
    "fr": "fra",
    "french": "fra",
    "de": "deu",
    "german": "deu",
    "es": "spa",
    "spanish": "spa",
    "it": "ita",
    "italian": "ita",
    "hu": "hun",
    "hungarian": "hun",
    "pt": "por",
    "portuguese": "por",
    "nl": "nld",
    "dutch": "nld",
    "pl": "pol",
    "polish": "pol",
    "cs": "ces",
    "czech": "ces",
    "sk": "slk",
    "slovak": "slk",
    "uk": "ukr",
    "ukrainian": "ukr",
    "ru": "rus",
    "russian": "rus",
    "tr": "tur",
    "turkish": "tur",
    "bg": "bul",
    "bulgarian": "bul",
    "hr": "hrv",
    "croatian": "hrv",
    "sr": "srp",
    "serbian": "srp",
    "el": "ell",
    "greek": "ell",
    "la": "lat",
    "latin": "lat",
}

_SURYA_LANGUAGE_MAP = {
    "ron": "ro",
    "eng": "en",
    "fra": "fr",
    "deu": "de",
    "spa": "es",
    "ita": "it",
    "hun": "hu",
    "por": "pt",
    "nld": "nl",
    "pol": "pl",
    "ces": "cs",
    "slk": "sk",
    "ukr": "uk",
    "rus": "ru",
    "tur": "tr",
    "bul": "bg",
    "hrv": "hr",
    "srp": "sr",
    "ell": "el",
    "lat": "la",
}
_SURYA_TO_TESSERACT_LANGUAGE_MAP = {v: k for k, v in _SURYA_LANGUAGE_MAP.items()}


def normalize_ocr_languages(languages=None) -> list[str]:
    """Normalize UI/API language values to Tesseract-style language codes."""
    if languages is None:
        raw_items: list[str] = list(DEFAULT_OCR_LANGUAGES)
    elif isinstance(languages, str):
        raw_items = [p for p in re.split(r"[+,\s;]+", languages.strip()) if p]
    else:
        raw_items = [str(p) for p in languages if str(p).strip()]

    normalized: list[str] = []
    for item in raw_items:
        code = str(item).strip().lower().replace("-", "_")
        code = _TESSERACT_LANGUAGE_ALIASES.get(code, code)
        if code and code not in normalized:
            normalized.append(code)

    return normalized or list(DEFAULT_OCR_LANGUAGES)


def normalize_tesseract_language_string(languages=None) -> str:
    return "+".join(normalize_ocr_languages(languages))


_BCP47_LANGUAGE_MAP = {
    "ron": "ro-RO",
    "eng": "en-US",
    "fra": "fr-FR",
    "deu": "de-DE",
    "spa": "es-ES",
    "ita": "it-IT",
    "hun": "hu-HU",
    "por": "pt-PT",
    "nld": "nl-NL",
    "pol": "pl-PL",
    "ces": "cs-CZ",
    "slk": "sk-SK",
    "ukr": "uk-UA",
    "rus": "ru-RU",
    "tur": "tr-TR",
    "bul": "bg-BG",
    "hrv": "hr-HR",
    "srp": "sr-RS",
    "ell": "el-GR",
}


def normalize_bcp47_languages(languages=None) -> list[str]:
    result: list[str] = []
    for code in normalize_ocr_languages(languages):
        tag = _BCP47_LANGUAGE_MAP.get(code, code[:2])
        if tag and tag not in result:
            result.append(tag)
    return result or ["ro-RO", "en-US"]


# ---------------------------------------------------------------------------
# Paged OCR result types
# ---------------------------------------------------------------------------

@dataclass
class PageOCR:
    """Per-page OCR data with bounding boxes. Used for the preview sidecar.

    Coordinates are in pixels at the DPI recorded on the parent PagedOCRResult
    (via to_json). `paragraphs` always present; `words` may be empty when the
    engine doesn't expose word-level bboxes (e.g., Docling)."""
    page: int                    # 1-indexed in the working PDF
    original_page: int           # 1-indexed in the source file
    rotation_applied: int        # 0, 90, 180, 270
    width_px: int
    height_px: int
    paragraphs: list[dict] = field(default_factory=list)
    words: list[dict] = field(default_factory=list)
    table_regions: list[dict] = field(default_factory=list)  # OpenCV detected tables
    figure_regions: list[dict] = field(default_factory=list)  # OpenCV detected figures
    stamp_regions: list[dict] = field(default_factory=list)  # OpenCV detected stamps
    geometry_transformed: bool = False  # preprocessing changed pixel geometry
    geometry_mapped: bool = False  # boxes have been mapped back to source raster
    layout_width_px: int = 0  # upright processed raster used for reading order
    layout_height_px: int = 0
    source_to_layout: list | None = None
    skipped_blank: bool = False


@dataclass
class PagedOCRResult:
    """Whole-document paged OCR result. `text` is the joined output used for
    .txt/.docx writing; `pages` feed the sidecar JSON for the preview panel."""
    text: str
    pages: list[PageOCR]

    def to_json(self, engine: str, source_path: str, dpi: int) -> dict:
        return {
            "version": 1,
            "source_path": source_path,
            "engine": engine,
            "dpi": dpi,
            "pages": [p.__dict__ for p in self.pages],
        }


def _page_image_geometry(img):
    from .geometry import image_geometry
    try:
        return image_geometry(img)
    except ValueError:
        return None


def _map_page_to_source(page: PageOCR, img=None, *, geometry=None) -> PageOCR:
    """Express OCR boxes in the original, EXIF-normalized working-page raster.

    The affine inverse maps all four corners; the axis-aligned enclosing box is
    conservative for redaction, while bbox_quad retains text orientation.
    Unknown legacy transforms remain unmapped so consumers can fail closed.
    """
    from .geometry import invert_matrix, transform_bbox, transform_points, transform_region
    if page.geometry_mapped:
        return page
    geometry = geometry if geometry is not None else (_page_image_geometry(img) if img is not None else None)
    if geometry is None:
        return page
    source_size, source_to_image = geometry
    inverse = invert_matrix(source_to_image)
    page.layout_width_px, page.layout_height_px = page.width_px, page.height_px
    page.source_to_layout = source_to_image
    for items in (page.paragraphs, page.words):
        for item in items:
            if not isinstance(item, dict) or not item.get("bbox"):
                continue
            x, y, w, h = map(float, item["bbox"])
            item["layout_bbox"] = list(item["bbox"])
            corners = ((x, y), (x + w, y), (x + w, y + h), (x, y + h))
            item["bbox_quad"] = transform_points(corners, inverse)
            item["bbox"] = transform_bbox(item["bbox"], inverse, source_size)
    for attr in ("table_regions", "figure_regions", "stamp_regions"):
        setattr(page, attr, [transform_region(region, inverse, source_size) for region in getattr(page, attr) if isinstance(region, dict)])
    page.width_px, page.height_px = source_size
    page.geometry_mapped = True
    return page


def _manual_regions_for_image(regions: list[dict], img) -> list[dict]:
    """Map source-percentage manual regions into the processed image space."""
    from .geometry import transform_normalized_region
    geometry = _page_image_geometry(img)
    if geometry is None:
        if regions:
            raise ValueError("Zonele manuale nu pot fi aplicate fără transformarea geometrică a imaginii")
        return []
    source_size, source_to_image = geometry
    mapped = []
    for region in regions:
        if region.get("_batchocr_image_coords"):
            mapped.append(dict(region))
            continue
        item = transform_normalized_region(region, source_to_image, source_size, img.size)
        if item["w"] <= 0 or item["h"] <= 0:
            continue
        item["_batchocr_image_coords"] = True
        mapped.append(item)
    return mapped


def _serialize_regions(regions) -> list[dict]:
    return [region.to_dict() if hasattr(region, "to_dict") else dict(region)
            for region in regions if hasattr(region, "to_dict") or isinstance(region, dict)]


def _image_preparation_requested(engine) -> bool:
    return bool(engine.use_preprocessing or any(engine.preprocessing_options.get(key) for key in
                ("detect_tables", "detect_figures", "detect_stamps", "remove_stamps")))


def _is_header_footer_label(label: str) -> bool:
    return (label or "").lower().replace(" ", "").replace("_", "-") in {
        "page-header", "page-footer", "pageheader", "pagefooter",
        "header", "footer", "footnote",
    }


# ── Table detection helpers ──────────────────────────────────────────────

def _bbox_overlap_ratio(bbox: tuple, regions: list) -> float:
    """Overlap ratio între un bbox (x,y,w,h) și o listă de TableRegion dicts."""
    if not regions:
        return 0.0
    ax, ay, aw, ah = bbox
    a_area = max(1, aw * ah)
    best = 0.0
    for r in regions:
        if isinstance(r, dict):
            rx, ry, rw, rh = r.get("x", 0), r.get("y", 0), r.get("w", 0), r.get("h", 0)
        elif isinstance(r, (tuple, list)) and len(r) >= 4:
            rx, ry, rw, rh = r[:4]
        else:
            rx, ry, rw, rh = r.x, r.y, r.w, r.h
        ix = max(ax, rx)
        iy = max(ay, ry)
        iw = min(ax + aw, rx + rw) - ix
        ih = min(ay + ah, ry + rh) - iy
        if iw > 0 and ih > 0:
            overlap = (iw * ih) / a_area
            if overlap > best:
                best = overlap
    return best


def _words_to_markdown_table(words: list[dict]) -> str | None:
    """Group OCR words into a conservative markdown table.

    Long Romanian legal-table headers often span visual boundaries, while data
    rows keep stable numeric columns. Infer the column count from data-like rows
    first, then assign every word to the nearest inferred column.
    """
    if len(words) < 4:
        return None
    sorted_words = sorted(words, key=lambda w: (w["bbox"][1], w["bbox"][0]))
    heights = [float(w["bbox"][3]) for w in sorted_words if float(w["bbox"][3]) > 0]
    if not heights:
        return None
    import statistics
    median_h = statistics.median(heights)
    widths = [float(w["bbox"][2]) for w in sorted_words if float(w["bbox"][2]) > 0]
    median_w = statistics.median(widths) if widths else median_h * 2.0
    min_x = min(float(w["bbox"][0]) for w in sorted_words)
    max_x = max(float(w["bbox"][0]) + float(w["bbox"][2]) for w in sorted_words)
    table_span = max(1.0, max_x - min_x)

    rows: list[list[dict]] = []
    for w in sorted_words:
        wy = float(w["bbox"][1]) + float(w["bbox"][3]) / 2.0
        placed = False
        for row in rows:
            row_y = sum(float(r["bbox"][1]) + float(r["bbox"][3]) / 2.0 for r in row) / len(row)
            if abs(wy - row_y) < median_h * 0.85:
                row.append(w)
                placed = True
                break
        if not placed:
            rows.append([w])
    rows = [sorted(row, key=lambda item: item["bbox"][0]) for row in rows]
    if len(rows) < 2:
        return None

    def clean_text(parts: list[str]) -> str:
        return " ".join(str(part or "").strip() for part in parts if str(part or "").strip()).strip()

    def cell_from_words(cell_words: list[dict]) -> dict:
        x0 = min(float(w["bbox"][0]) for w in cell_words)
        x1 = max(float(w["bbox"][0]) + float(w["bbox"][2]) for w in cell_words)
        return {
            "center": (x0 + x1) / 2.0,
            "text": clean_text([str(w.get("text", "")) for w in cell_words]),
        }

    cell_gap_threshold = max(median_h * 3.0, median_w * 1.25, table_span * 0.035)

    def row_to_cells(row: list[dict]) -> list[dict]:
        cells: list[dict] = []
        current: list[dict] = []
        prev_right: float | None = None
        for w in row:
            x = float(w["bbox"][0])
            right = x + float(w["bbox"][2])
            if current and prev_right is not None and (x - prev_right) > cell_gap_threshold:
                cells.append(cell_from_words(current))
                current = []
            current.append(w)
            prev_right = right
        if current:
            cells.append(cell_from_words(current))
        return cells

    row_cells = [row_to_cells(row) for row in rows]
    candidate_counts = [
        len(cells)
        for cells in (row_cells[1:] if len(row_cells) > 2 else row_cells)
        if 2 <= len(cells) <= 8
    ]
    if not candidate_counts:
        return None
    frequencies = {count: candidate_counts.count(count) for count in set(candidate_counts)}
    ncols = max(frequencies, key=lambda count: (frequencies[count], count))
    if ncols < 2:
        return None

    anchor_rows = [cells for cells in row_cells if len(cells) == ncols]
    if not anchor_rows:
        return None
    col_centers: list[float] = []
    for idx in range(ncols):
        centers = [float(cells[idx]["center"]) for cells in anchor_rows if idx < len(cells)]
        if not centers:
            return None
        col_centers.append(float(statistics.median(centers)))
    if any(col_centers[i] >= col_centers[i + 1] for i in range(len(col_centers) - 1)):
        return None

    boundaries = [-float("inf")]
    boundaries.extend((left + right) / 2.0 for left, right in zip(col_centers, col_centers[1:]))
    boundaries.append(float("inf"))

    table_rows: list[list[str]] = []
    for row in rows:
        cells: list[list[dict]] = [[] for _ in range(ncols)]
        for w in row:
            wx_center = float(w["bbox"][0]) + float(w["bbox"][2]) / 2.0
            best_col = next(
                (idx for idx in range(ncols) if boundaries[idx] <= wx_center < boundaries[idx + 1]),
                min(range(ncols), key=lambda idx: abs(wx_center - col_centers[idx])),
            )
            cells[best_col].append(w)
        table_rows.append([
            clean_text([str(w.get("text", "")) for w in sorted(cell, key=lambda item: item["bbox"][0])])
            for cell in cells
        ])

    if len(table_rows) < 2:
        return None

    lines = [
        "| " + " | ".join(table_rows[0]) + " |",
        "| " + " | ".join(["---"] * ncols) + " |",
    ]
    for r in table_rows[1:]:
        lines.append("| " + " | ".join(r) + " |")
    return "\n".join(lines)


def _is_markdown_table_text(text: str) -> bool:
    """Detectează dacă un text e un tabel markdown (pipe-delimited)."""
    lines = [l.strip() for l in str(text or "").splitlines() if l.strip()]
    table_lines = [l for l in lines if l.startswith("|") and l.endswith("|")]
    return len(table_lines) >= 2 and len(table_lines) == len(lines)


def _load_manual_preprocess_regions(path: str, page: int) -> list[dict]:
    try:
        src = Path(str(path))
        sidecar = src.with_suffix(src.suffix + ".prepregions.json")
        if not sidecar.is_file():
            return []
        data = json.loads(sidecar.read_text(encoding="utf-8"))
        regions = data.get("regions", {}).get(str(page), [])
        return [
            r for r in regions
            if isinstance(r, dict) and str(r.get("source", "")).lower() != "detected"
        ]
    except Exception:
        return []


def _has_manual_preprocess_regions(path: str) -> bool:
    try:
        src = Path(str(path))
        sidecar = src.with_suffix(src.suffix + ".prepregions.json")
        if not sidecar.is_file():
            return False
        data = json.loads(sidecar.read_text(encoding="utf-8"))
        return any(
            any(
                isinstance(r, dict) and str(r.get("source", "")).lower() != "detected"
                for r in regions
            )
            for regions in data.get("regions", {}).values()
        )
    except Exception:
        return False


def _region_percent_to_bbox(region: dict, width: int, height: int) -> tuple[int, int, int, int]:
    x = int(max(0, min(100, float(region.get("x", 0)))) * width / 100.0)
    y = int(max(0, min(100, float(region.get("y", 0)))) * height / 100.0)
    w = int(max(0, min(100, float(region.get("w", 0)))) * width / 100.0)
    h = int(max(0, min(100, float(region.get("h", 0)))) * height / 100.0)
    x = max(0, min(width - 1, x)) if width > 1 else 0
    y = max(0, min(height - 1, y)) if height > 1 else 0
    w = max(1, min(width - x, w))
    h = max(1, min(height - y, h))
    return x, y, w, h


def _apply_manual_non_text_regions(
    img,
    regions: list[dict],
    *,
    remove_stamps: bool = False,
    remove_tables: bool = False,
):
    """Mask confirmed figures/stamps before OCR.

    Stamp regions use color-aware cleanup so black text under colored stamps
    has a better chance to remain visible. Figure regions marked `remove` are
    blanked because they should not be OCRed.
    """
    if not regions:
        return img
    try:
        import cv2
        import numpy as np
        from PIL import Image
    except Exception:
        return img

    arr = np.array(img.convert("RGB"))
    for region in regions:
        kind = str(region.get("type", "")).lower()
        action = str(region.get("action", "")).lower()
        if kind not in {"stamp", "figure", "table"}:
            continue
        if kind == "table":
            if not remove_tables:
                continue
            action = "remove"
        if kind == "figure" and action not in {"remove", "skip"}:
            continue
        if kind == "stamp" and not (remove_stamps or action == "remove"):
            continue
        x, y, w, h = _region_percent_to_bbox(region, arr.shape[1], arr.shape[0])
        roi = arr[y:y + h, x:x + w]
        if roi.size == 0:
            continue
        selection = np.ones((h, w), dtype=bool)
        quad = region.get("quad")
        if isinstance(quad, (list, tuple)) and len(quad) == 4:
            points = np.asarray([[float(px) * img.width / 100 - x, float(py) * img.height / 100 - y]
                                 for px, py in quad], dtype=np.float32)
            if not np.isfinite(points).all():
                raise ValueError("Coordonate de selecție invalide")
            polygon = np.zeros((h, w), dtype=np.uint8)
            cv2.fillPoly(polygon, [np.round(points).astype(np.int32)], 1)
            selection = polygon.astype(bool)
        if kind == "stamp":
            hsv = cv2.cvtColor(roi, cv2.COLOR_RGB2HSV)
            sat = hsv[:, :, 1]
            val = hsv[:, :, 2]
            mask = (sat > 45) & (val > 45) & selection
            if float(np.count_nonzero(mask)) / max(1, np.count_nonzero(selection)) < 0.02 and region.get("source") == "manual":
                roi[selection] = [255, 255, 255]
            else:
                roi[mask] = [255, 255, 255]
        else:
            roi[selection] = [255, 255, 255]
        arr[y:y + h, x:x + w] = roi
    result = Image.fromarray(arr)
    result.info.update(img.info)
    return result


def _prepare_manual_preprocess_page(
    path: str,
    page: int,
    img,
    *,
    remove_stamps: bool = False,
    remove_tables: bool = False,
):
    regions = _load_manual_preprocess_regions(path, page)
    if not regions:
        return img, []
    img = _apply_manual_non_text_regions(
        img,
        _manual_regions_for_image(regions, img),
        remove_stamps=remove_stamps,
        remove_tables=remove_tables,
    )
    return img, _manual_regions_for_image(regions, img)


def _manual_table_bboxes(regions: list[dict], width: int, height: int) -> list[tuple[int, int, int, int]]:
    return [
        _region_percent_to_bbox(r, width, height)
        for r in regions
        if str(r.get("type", "")).lower() == "table"
    ]


def _manual_table_texts(img, regions: list[dict], languages: str) -> list[str]:
    out: list[str] = []
    for region in regions:
        if str(region.get("type", "")).lower() != "table":
            continue
        table_text = _ocr_manual_table_region(img, region, languages)
        if table_text:
            out.append(table_text)
    return out


def _pixel_bbox_from_region(region, width: int, height: int) -> tuple[int, int, int, int]:
    if isinstance(region, dict):
        x = int(float(region.get("x", 0) or 0))
        y = int(float(region.get("y", 0) or 0))
        w = int(float(region.get("w", 0) or 0))
        h = int(float(region.get("h", 0) or 0))
    else:
        x = int(float(getattr(region, "x", 0) or 0))
        y = int(float(getattr(region, "y", 0) or 0))
        w = int(float(getattr(region, "w", 0) or 0))
        h = int(float(getattr(region, "h", 0) or 0))
    x = max(0, min(max(0, width - 1), x)) if width > 1 else 0
    y = max(0, min(max(0, height - 1), y)) if height > 1 else 0
    w = max(1, min(max(1, width - x), w))
    h = max(1, min(max(1, height - y), h))
    return x, y, w, h


def _blank_pixel_bboxes(img, bboxes: list[tuple[int, int, int, int]]):
    if not bboxes:
        return img
    try:
        from PIL import ImageDraw
    except Exception:
        return img
    out = img.copy()
    draw = ImageDraw.Draw(out)
    for x, y, w, h in bboxes:
        pad = max(2, min(out.width, out.height) // 500)
        draw.rectangle(
            [
                max(0, x - pad),
                max(0, y - pad),
                min(out.width, x + w + pad),
                min(out.height, y + h + pad),
            ],
            fill="white",
        )
    return out


def _trim_detected_table_words(words: list[dict]) -> tuple[list[dict], int | None]:
    if len(words) < 4:
        return words, None
    import statistics
    heights = [float(w["bbox"][3]) for w in words if float(w["bbox"][3]) > 0]
    if not heights:
        return words, None
    median_h = statistics.median(heights)
    rows: list[list[dict]] = []
    for w in sorted(words, key=lambda item: (item["bbox"][1], item["bbox"][0])):
        wy = float(w["bbox"][1]) + float(w["bbox"][3]) / 2.0
        for row in rows:
            row_y = sum(float(r["bbox"][1]) + float(r["bbox"][3]) / 2.0 for r in row) / len(row)
            if abs(wy - row_y) < median_h * 0.85:
                row.append(w)
                break
        else:
            rows.append([w])
    if len(rows) < 3:
        return words, None
    last_numeric = -1
    for idx, row in enumerate(rows):
        numeric_tokens = sum(1 for w in row if re.search(r"\d", str(w.get("text", ""))))
        if numeric_tokens >= 2:
            last_numeric = idx
    if last_numeric < 1 or last_numeric >= len(rows) - 1:
        return words, None
    kept_rows = rows[:last_numeric + 1]
    kept_ids = {id(w) for row in kept_rows for w in row}
    trimmed = [w for w in words if id(w) in kept_ids]
    bottom = max(int(w["bbox"][1]) + int(w["bbox"][3]) for w in trimmed) if trimmed else None
    return trimmed or words, bottom


def _ocr_detected_table_region_with_bbox(img, region, languages: str) -> tuple[str | None, tuple[int, int, int, int] | None]:
    try:
        import pytesseract
    except Exception:
        return None, None
    x, y, w, h = _pixel_bbox_from_region(region, img.width, img.height)
    if w < img.width * 0.10 or h < img.height * 0.025:
        return None, None
    pad = max(4, min(img.width, img.height) // 250)
    x0 = max(0, x - pad)
    y0 = max(0, y - pad)
    x1 = min(img.width, x + w + pad)
    y1 = min(img.height, y + h + pad)
    crop = img.crop((x0, y0, x1, y1))
    try:
        data = pytesseract.image_to_data(
            crop,
            lang=languages,
            config="--oem 1 --psm 6",
            output_type=pytesseract.Output.DICT,
        )
    except Exception:
        return None, None
    words: list[dict] = []
    for idx, text in enumerate(data.get("text", [])):
        value = str(text or "").strip()
        if not value:
            continue
        try:
            confidence = float(data.get("conf", ["-1"])[idx])
        except Exception:
            confidence = -1.0
        if confidence >= 0 and confidence < 25:
            continue
        bx = int(data.get("left", [0])[idx])
        by = int(data.get("top", [0])[idx])
        bw = int(data.get("width", [0])[idx])
        bh = int(data.get("height", [0])[idx])
        if bw <= 0 or bh <= 0:
            continue
        words.append({"text": value, "bbox": [bx, by, bw, bh]})
    words, trimmed_bottom = _trim_detected_table_words(words)
    text = _words_to_markdown_table(words)
    if not text:
        return None, None
    if trimmed_bottom is not None:
        y1 = min(y1, y0 + trimmed_bottom + pad)
    return text, (x0, y0, max(1, x1 - x0), max(1, y1 - y0))


def _ocr_detected_table_region(img, region, languages: str) -> str | None:
    text, _bbox = _ocr_detected_table_region_with_bbox(img, region, languages)
    return text


def _detected_table_texts_and_bboxes(
    img,
    manual_regions: list[dict],
    languages: str,
    enabled: bool,
) -> tuple[list[str], list[tuple[int, int, int, int]]]:
    if not enabled:
        return [], []
    try:
        from .preprocessing import detect_table_regions
        regions = detect_table_regions(img)
    except Exception:
        return [], []
    manual_bboxes = _manual_table_bboxes(manual_regions, img.width, img.height)
    out_texts: list[str] = []
    out_bboxes: list[tuple[int, int, int, int]] = []
    for region in regions:
        bbox = _pixel_bbox_from_region(region, img.width, img.height)
        if manual_bboxes and _bbox_overlap_ratio(bbox, manual_bboxes) > 0.35:
            continue
        text, effective_bbox = _ocr_detected_table_region_with_bbox(img, region, languages)
        if text:
            out_texts.append(text)
            out_bboxes.append(effective_bbox or bbox)
    return out_texts, out_bboxes


def _manual_table_paragraphs(img, regions: list[dict], languages: str, page_idx: int) -> list[dict]:
    paragraphs: list[dict] = []
    for idx, region in enumerate(regions):
        if str(region.get("type", "")).lower() != "table":
            continue
        table_text = _ocr_manual_table_region(img, region, languages)
        if not table_text:
            continue
        x, y, w, h = _region_percent_to_bbox(region, img.width, img.height)
        paragraphs.append({
            "id": f"p{page_idx}_manual_table_{idx}",
            "bbox": [x, y, w, h],
            "text": table_text,
            "kind": "table",
        })
    return paragraphs


@contextmanager
def _manual_preprocessed_pdf(
    path: str, dpi: int, *, remove_stamps: bool = False, page_map=None,
    prepare_image=None, page_geometry=None, manual_paragraphs=None, table_languages="ron+eng",
    skip_blank_pages: bool = False,
):
    """Prepare Docling input and retain the exact mapping of each raster page."""
    if not _has_manual_preprocess_regions(path) and prepare_image is None and not is_image_file(path) and not skip_blank_pages:
        yield path
        return

    import io
    geometry_out = page_geometry if page_geometry is not None else {}
    manual_out = manual_paragraphs if manual_paragraphs is not None else {}
    tmp_pdf = ""
    iterator = _iter_pages_as_images(path, dpi)
    try:
        with fitz.open() as output:
            for page_idx, raw_image in enumerate(iterator, start=1):
                original_page = page_map[page_idx - 1] if page_map and page_idx <= len(page_map) else page_idx
                preparation = prepare_image(raw_image) if prepare_image else (raw_image, [], [], [])
                image, table_regions, figure_regions, stamp_regions = preparation
                regions = _manual_regions_for_image(_load_manual_preprocess_regions(path, original_page), image)
                paragraphs = _manual_table_paragraphs(image, regions, table_languages, page_idx)
                manual_out[page_idx] = paragraphs
                geometry_out[page_idx] = {
                    "geometry": _page_image_geometry(image), "size": image.size,
                    "transformed": bool(image.info.get("batchocr_geometry_transformed")),
                    "table_regions": _serialize_regions(table_regions),
                    "figure_regions": _serialize_regions(figure_regions),
                    "stamp_regions": _serialize_regions(stamp_regions),
                    "blank": False,
                }
                prepared = _apply_manual_non_text_regions(image, regions, remove_stamps=remove_stamps)
                # Do not erase a table whose reconstruction failed.
                reconstructed_ids = {p["id"] for p in paragraphs}
                reconstructed_regions = [r for idx, r in enumerate(regions)
                                         if f"p{page_idx}_manual_table_{idx}" in reconstructed_ids]
                prepared = _apply_manual_non_text_regions(prepared, reconstructed_regions, remove_tables=True)
                if not paragraphs and _should_skip_blank_page(prepared, skip_blank_pages):
                    geometry_out[page_idx]["blank"] = True
                else:
                    geometry_out[page_idx]["conversion_page"] = output.page_count + 1
                    buffer = io.BytesIO()
                    prepared.convert("RGB").save(buffer, format="PNG")
                    page = output.new_page(width=prepared.width * 72 / dpi, height=prepared.height * 72 / dpi)
                    page.insert_image(page.rect, stream=buffer.getvalue())
                if prepared is not image:
                    prepared.close()
                if image is not raw_image:
                    image.close()
                raw_image.close()
            if not geometry_out:
                raise ValueError("Documentul nu conține pagini")
            if output.page_count:
                fd, tmp_pdf = tempfile.mkstemp(suffix=".manual-prep.pdf")
                os.close(fd)
                output.save(tmp_pdf)
        yield tmp_pdf or None
    finally:
        close = getattr(iterator, "close", None)
        if close:
            close()
        if tmp_pdf:
            Path(tmp_pdf).unlink(missing_ok=True)


def _ocr_manual_table_region(img, region: dict, languages: str) -> str | None:
    """OCR a confirmed table by user-defined rows/columns into markdown."""
    try:
        import pytesseract
    except Exception:
        return None

    rows = max(1, min(50, int(region.get("rows") or 2)))
    cols = max(1, min(20, int(region.get("cols") or 2)))
    if rows < 1 or cols < 1:
        return None
    x, y, w, h = _region_percent_to_bbox(region, img.width, img.height)
    table_image = img
    quad = region.get("quad")
    if isinstance(quad, (list, tuple)) and len(quad) == 4:
        # Preserve the selection's own row/column axes when the page was
        # rotated or deskewed after the user defined the table grid.
        import cv2
        import numpy as np
        from PIL import Image
        points = np.asarray([[float(px) * img.width / 100.0, float(py) * img.height / 100.0] for px, py in quad], dtype=np.float32)
        if not np.isfinite(points).all():
            raise ValueError("Coordonate de tabel invalide")
        w = max(1, int(round(max(np.linalg.norm(points[1] - points[0]), np.linalg.norm(points[2] - points[3])))))
        h = max(1, int(round(max(np.linalg.norm(points[3] - points[0]), np.linalg.norm(points[2] - points[1])))))
        target = np.asarray([[0, 0], [w, 0], [w, h], [0, h]], dtype=np.float32)
        # Both sets are pixel-edge coordinates; OpenCV samples pixel centres.
        transform = cv2.getPerspectiveTransform(points - 0.5, target - 0.5)
        warped = cv2.warpPerspective(np.asarray(img.convert("RGB")), transform, (w, h), borderMode=cv2.BORDER_CONSTANT, borderValue=(255, 255, 255))
        table_image = Image.fromarray(warped)
        x = y = 0

    raw_cols = region.get("colLines")
    raw_rows = region.get("rowLines")
    if isinstance(raw_cols, list) and len(raw_cols) >= 2:
        col_lines = [max(0.0, min(100.0, float(v))) / 100.0 for v in raw_cols]
    else:
        col_lines = [i / cols for i in range(cols + 1)]
    if isinstance(raw_rows, list) and len(raw_rows) >= 2:
        row_lines = [max(0.0, min(100.0, float(v))) / 100.0 for v in raw_rows]
    else:
        row_lines = [i / rows for i in range(rows + 1)]
    col_lines = sorted(set([0.0, 1.0] + col_lines))
    row_lines = sorted(set([0.0, 1.0] + row_lines))

    table: list[list[str]] = []
    try:
        for r in range(len(row_lines) - 1):
            row: list[str] = []
            for c in range(len(col_lines) - 1):
                cx = x + int(w * col_lines[c])
                cy = y + int(h * row_lines[r])
                cw = max(1, int(w * (col_lines[c + 1] - col_lines[c])))
                ch = max(1, int(h * (row_lines[r + 1] - row_lines[r])))
                with table_image.crop((cx, cy, min(table_image.width, cx + cw), min(table_image.height, cy + ch))) as cell:
                    txt = pytesseract.image_to_string(cell, lang=languages, config="--oem 1 --psm 6")
                row.append(" ".join(str(txt or "").split()))
            table.append(row)
    finally:
        if table_image is not img:
            table_image.close()
    if not table or not any(value.strip() for row in table for value in row):
        return None
    width = max(len(r) for r in table)
    for row in table:
        while len(row) < width:
            row.append("")
    out = ["| " + " | ".join(table[0]) + " |"]
    out.append("| " + " | ".join(["---"] * width) + " |")
    for row in table[1:]:
        out.append("| " + " | ".join(row) + " |")
    return "\n".join(out)


def is_image_file(path: str) -> bool:
    return Path(path).suffix.lower() in IMAGE_EXTENSIONS


def is_pdf_file(path: str) -> bool:
    return Path(path).suffix.lower() in PDF_EXTENSIONS


def _iter_pages_as_images(path: str, dpi: int = 300):
    """Yields PIL.Image pentru fiecare „pagină" din input:
      - PDF: fiecare pagină rendered la `dpi`
      - TIFF multi-frame: fiecare frame
      - JPG/PNG/BMP/WEBP/GIF: o singură imagine
    Imaginile returnate sunt în mod RGB sau RGBA."""
    from PIL import Image as _PILImage, ImageOps as _PILImageOps

    ext = Path(path).suffix.lower()
    if ext in PDF_EXTENSIONS:
        doc = fitz.open(path)
        try:
            scale = dpi / 72.0
            mat = fitz.Matrix(scale, scale)
            for page in doc:
                pix = page.get_pixmap(matrix=mat)
                mode = "RGBA" if pix.alpha else "RGB"
                yield _PILImage.frombytes(mode, (pix.width, pix.height), pix.samples)
        finally:
            doc.close()
        return

    if ext in IMAGE_EXTENSIONS:
        source = _PILImage.open(path)
        try:
            frame_count = getattr(source, "n_frames", 1) if ext in (".tif", ".tiff") else 1
            for frame in range(frame_count):
                source.seek(frame)
                img = _PILImageOps.exif_transpose(source.copy())
                if img.mode in ("RGBA", "LA") or "transparency" in img.info:
                    rgba = img.convert("RGBA")
                    img = _PILImage.alpha_composite(_PILImage.new("RGBA", rgba.size, "white"), rgba).convert("RGB")
                elif img.mode != "RGB":
                    img = img.convert("RGB")
                yield img
        finally:
            source.close()
        return
    raise ValueError(f"Format neacceptat: {ext}. Acceptate: {sorted(SUPPORTED_INPUT_EXTS)}")


def _iter_pages_as_image_pairs(path: str, dpi: int, highres_dpi: int):
    """Yield low/high resolution PIL images for engines that split detection/OCR."""
    from PIL import Image as _PILImage

    ext = Path(path).suffix.lower()
    if ext in PDF_EXTENSIONS:
        doc = fitz.open(path)
        try:
            low_mat = fitz.Matrix(dpi / 72.0, dpi / 72.0)
            high_mat = fitz.Matrix(highres_dpi / 72.0, highres_dpi / 72.0)
            for page in doc:
                low_pix = page.get_pixmap(matrix=low_mat)
                high_pix = page.get_pixmap(matrix=high_mat)
                low_mode = "RGBA" if low_pix.alpha else "RGB"
                high_mode = "RGBA" if high_pix.alpha else "RGB"
                yield (
                    _PILImage.frombytes(low_mode, (low_pix.width, low_pix.height), low_pix.samples),
                    _PILImage.frombytes(high_mode, (high_pix.width, high_pix.height), high_pix.samples),
                )
        finally:
            doc.close()
        return

    for img in _iter_pages_as_images(path, dpi):
        yield img, img.copy()


# ---------------------------------------------------------------------------
# Concurență OCR — buget global de CPU partajat între paralelismul pe fișiere
# (BatchProcessor) și paralelismul pe pagini (engine-uri CPU ca Tesseract).
# ---------------------------------------------------------------------------

def ocr_cpu_budget() -> int:
    """Numărul de operații OCR CPU rulate simultan.

    Implicit = numărul de nuclee. Suprascriere prin `BATCHOCR_OCR_THREADS`
    (util pe mașini cu RAM puțin sau pentru depanare: `=1` revine la serial).
    """
    raw = (os.environ.get("BATCHOCR_OCR_THREADS") or "").strip()
    if raw:
        try:
            return max(1, int(raw))
        except ValueError:
            pass
    return max(1, os.cpu_count() or 4)


# Buget fix pe durata procesului. Semaforul mărginește numărul TOTAL de pagini
# OCR-izate concurent, indiferent câte fișiere rulează în paralel — așa nu
# oversubscribem CPU-ul și ținem și memoria mărginită (cel mult `budget`
# imagini randate simultan).
_OCR_CPU_BUDGET = ocr_cpu_budget()
_OCR_CPU_SEMAPHORE = threading.BoundedSemaphore(_OCR_CPU_BUDGET)


def _limit_tesseract_omp_threads() -> None:
    """Lasă fiecare proces tesseract single-thread (OpenMP).

    Tesseract paralelizează intern prin OpenMP cu scalare slabă. Când rulăm
    multe pagini/fișiere în paralel, e mai eficient un proces tesseract per
    nucleu decât puține procese cu câte 4 thread-uri interne. Respectăm o
    valoare deja pusă de utilizator (de aceea `setdefault`).
    """
    os.environ.setdefault("OMP_THREAD_LIMIT", "1")


def _ocr_pages_parallel(image_iter, worker, *, total, progress=None, label="OCR"):
    """Aplică `worker(page_idx, img)` pe pagini concurent, mărginit de bugetul
    global de CPU OCR, întorcând rezultatele în ordinea paginilor.

    Randarea paginilor (iteratorul) rămâne pe thread-ul apelant — PyMuPDF nu e
    thread-safe; doar `worker` rulează în paralel. Permisul global se ia ÎNAINTE
    de a randa pagina următoare, deci numărul de imagini în memorie simultan e
    cel mult bugetul, iar un singur PDF mare poate satura singur toate nucleele.
    """
    budget = _OCR_CPU_BUDGET
    sem = _OCR_CPU_SEMAPHORE
    iterator = iter(image_iter)
    if budget <= 1 or (total or 0) <= 1:
        out = []
        try:
            while True:
                with sem:
                    try:
                        img = next(iterator)
                    except StopIteration:
                        break
                    out.append(worker(len(out) + 1, img))
                if progress:
                    progress(len(out), total, label)
        finally:
            close = getattr(iterator, "close", None)
            if close:
                close()
        return out

    from concurrent.futures import ThreadPoolExecutor, wait, FIRST_COMPLETED

    results: dict[int, object] = {}
    futures: dict = {}
    done = 0

    def _job(idx, img):
        try:
            return worker(idx, img)
        finally:
            sem.release()

    def _harvest(block: bool) -> None:
        nonlocal done
        if not futures:
            return
        ready, _ = wait(
            list(futures),
            timeout=None if block else 0,
            return_when=FIRST_COMPLETED,
        )
        for fut in ready:
            idx = futures.pop(fut)
            results[idx] = fut.result()
            done += 1
            if progress:
                progress(done, total, label)

    pool = ThreadPoolExecutor(max_workers=budget, thread_name_prefix="ocrpage")
    try:
        i = 0
        while True:
            sem.acquire()
            try:
                img = next(iterator)
            except StopIteration:
                sem.release()
                break
            except BaseException:
                sem.release()
                raise
            i += 1
            try:
                futures[pool.submit(_job, i, img)] = i
            except BaseException:
                sem.release()
                raise
            _harvest(block=False)
        while futures:
            _harvest(block=True)
    finally:
        try:
            close = getattr(iterator, "close", None)
            if close:
                close()
        finally:
            pool.shutdown(wait=True)
    return [results[k] for k in sorted(results)]


def _count_input_pages(path: str) -> int:
    ext = Path(path).suffix.lower()
    try:
        if ext in PDF_EXTENSIONS:
            doc = fitz.open(path)
            try:
                return max(1, int(doc.page_count))
            finally:
                doc.close()
        if ext in IMAGE_EXTENSIONS:
            if ext in (".tif", ".tiff"):
                from PIL import Image as _PILImage

                img = _PILImage.open(path)
                try:
                    return max(1, int(getattr(img, "n_frames", 1) or 1))
                finally:
                    img.close()
            return 1
    except Exception:
        return 1
    return 1


# Normalizare bullet-uri inline topite de OCR: „intro: e A; e B; e C"
_PARA_SEP_OCR = re.compile(r"\n\s*\n")
_SENT_SPLIT = re.compile(r"(?<=[;:.])\s+")
_BULLET_ITEM = re.compile(r"^\s*([•●◆○·*\-]|[eE])\s+(.+)$", re.DOTALL)


def _normalize_inline_bullets(text: str) -> str:
    out_paragraphs: list[str] = []
    for para in _PARA_SEP_OCR.split(text):
        para = para.strip()
        if not para:
            continue
        parts = _SENT_SPLIT.split(para)
        items: list[str] = []
        intro_parts: list[str] = []
        for p in parts:
            m = _BULLET_ITEM.match(p.strip())
            if m:
                content = m.group(2).strip().rstrip(";.,").strip()
                content = re.sub(r"^\s*[eE]\s+", "", content).strip()
                if content:
                    items.append(content)
            elif p.strip():
                intro_parts.append(p.strip())
        if len(items) >= 2 and sum(1 for it in items if it and it[0].isupper()) >= max(2, (len(items) * 3) // 4):
            if intro_parts:
                out_paragraphs.append(" ".join(intro_parts))
            out_paragraphs.append("\n".join(f"- {it}" for it in items))
        else:
            out_paragraphs.append(para)
    return "\n\n".join(out_paragraphs)



def _xywh_from_xyxy_bbox(raw_bbox) -> list[int] | None:
    if not isinstance(raw_bbox, (list, tuple)) or len(raw_bbox) < 4:
        return None
    try:
        x1, y1, x2, y2 = [float(v) for v in raw_bbox[:4]]
    except (TypeError, ValueError):
        return None
    return [
        int(round(x1)),
        int(round(y1)),
        max(1, int(round(x2 - x1))),
        max(1, int(round(y2 - y1))),
    ]


def _order_xyxy_line_rows(
    rows: list,
    *,
    line_getter,
    text_getter,
    kind_getter=None,
    page_width: float | None = None,
    page_height: float | None = None,
) -> list:
    if len(rows) <= 1:
        return list(rows)

    records: list[dict] = []
    max_right = 0
    max_bottom = 0
    for idx, row in enumerate(rows):
        line = line_getter(row)
        bbox = _xywh_from_xyxy_bbox(getattr(line, "bbox", None))
        if bbox is None:
            return sorted(rows, key=lambda r: (
                getattr(line_getter(r), "bbox", [0, 0, 0, 0])[1],
                getattr(line_getter(r), "bbox", [0, 0, 0, 0])[0],
            ))
        max_right = max(max_right, bbox[0] + bbox[2])
        max_bottom = max(max_bottom, bbox[1] + bbox[3])
        records.append({
            "bbox": bbox,
            "text": text_getter(row),
            "kind": kind_getter(row) if kind_getter else "",
            "_row": row,
            "_idx": idx,
        })

    width = float(page_width or max_right or 1)
    height = float(page_height or max_bottom or 1)
    return [record["_row"] for record in order_layout_items(records, width, height)]



# ---------------------------------------------------------------------------
# Utilities
# ---------------------------------------------------------------------------

def find_tesseract() -> str | None:
    """Detectează calea către tesseract pe PATH sau în locații standard."""
    found = shutil.which("tesseract")
    if found:
        return found

    import sys as _sys
    if _sys.platform == "win32":
        candidates = [
            r"C:\Program Files\Tesseract-OCR\tesseract.exe",
            r"C:\Program Files (x86)\Tesseract-OCR\tesseract.exe",
            os.path.expandvars(r"%LOCALAPPDATA%\Tesseract-OCR\tesseract.exe"),
        ]
    else:
        candidates = [
            "/opt/homebrew/bin/tesseract",   # macOS Apple Silicon (Homebrew)
            "/usr/local/bin/tesseract",      # macOS Intel (Homebrew) / Linux local
            "/opt/local/bin/tesseract",      # macOS MacPorts
            "/usr/bin/tesseract",            # Linux system
            "/snap/bin/tesseract",           # Linux snap
        ]

    for c in candidates:
        if os.path.isfile(c):
            return c
    return None


def check_romanian_data(tesseract_path: str) -> bool:
    """Verifică dacă modelul 'ron' e instalat în Tesseract."""
    try:
        import pytesseract

        pytesseract.pytesseract.tesseract_cmd = tesseract_path
        return "ron" in pytesseract.get_languages(config="")
    except Exception:
        return False


def list_tesseract_languages(tesseract_path: str | None = None) -> list[str]:
    """Return installed Tesseract language data codes, sorted."""
    path = tesseract_path or find_tesseract()
    if not path:
        return []
    try:
        import pytesseract

        pytesseract.pytesseract.tesseract_cmd = path
        return sorted(str(lang) for lang in pytesseract.get_languages(config=""))
    except Exception:
        return []


# ---------------------------------------------------------------------------
# Base
# ---------------------------------------------------------------------------

class OCREngineBase(ABC):
    name: str = "base"

    # Flag + procentaje partajate pe toate engines. Când `exclude_header_footer`
    # e True, se filtrează text din top `header_ratio` și bottom `footer_ratio`
    # din pagină, plus blocuri cu label page_header/footer (Docling/Surya/Chandra).
    exclude_header_footer: bool = False
    header_ratio: float = DEFAULT_HEADER_RATIO
    footer_ratio: float = DEFAULT_FOOTER_RATIO

    def set_progress_callback(self, callback) -> None:
        callbacks = getattr(self, "_progress_callbacks", None)
        if callbacks is None:
            callbacks = {}
            setattr(self, "_progress_callbacks", callbacks)
        callbacks[threading.get_ident()] = callback

    def clear_progress_callback(self) -> None:
        callbacks = getattr(self, "_progress_callbacks", None)
        if callbacks is not None:
            callbacks.pop(threading.get_ident(), None)

    def _notify_progress(self, done: int, total: int, label: str = "OCR") -> None:
        callbacks = getattr(self, "_progress_callbacks", None)
        if not callbacks:
            return
        callback = callbacks.get(threading.get_ident())
        if callback is None:
            return
        try:
            total_i = max(1, int(total or 1))
            done_i = max(0, min(total_i, int(done or 0)))
            callback(done_i, total_i, label)
        except Exception:
            pass

    @property
    @abstractmethod
    def available(self) -> bool: ...

    @abstractmethod
    def process_pdf(self, pdf_path: str) -> str: ...

    @abstractmethod
    def process_pdf_structured(self, pdf_path: str) -> list[tuple[str, float]]: ...

    def process_pdf_paged(self, pdf_path: str, page_map: list[int] | None = None) -> "PagedOCRResult":
        """Default fallback: delegate to process_pdf, return empty pages.
        Concrete engines override this to return real per-page bbox data.

        `page_map` (optional) maps working-pdf page index (1-based) back to the
        source page number, for engines that care to surface original_page."""
        text = self.process_pdf(pdf_path)
        return PagedOCRResult(text=text, pages=[])


def _in_header_footer_zone(
    y_top: float, y_bottom: float, page_height: float,
    header_ratio: float = DEFAULT_HEADER_RATIO,
    footer_ratio: float = DEFAULT_FOOTER_RATIO,
    page_number: int | None = None,
    header_first_only: bool = False,
    footer_first_only: bool = False,
) -> bool:
    """True dacă centrul vertical al bbox-ului e în zona header (top X%) sau
    footer (bottom Y%). Ratios configurabile separat."""
    if page_height <= 0:
        return False
    is_first_page = page_number in (None, 1)
    header_active = header_ratio > 0 and (not header_first_only or is_first_page)
    footer_active = footer_ratio > 0 and (not footer_first_only or is_first_page)
    if not header_active and not footer_active:
        return False
    header_limit = page_height * header_ratio
    footer_limit = page_height * (1.0 - footer_ratio)
    center = (y_top + y_bottom) / 2
    return (header_active and center < header_limit) or (footer_active and center > footer_limit)


def _hf_exclusion_active_for_page(
    page_number: int | None,
    header_first_only: bool = False,
    footer_first_only: bool = False,
) -> bool:
    is_first_page = page_number in (None, 1)
    return (not header_first_only or is_first_page) or (not footer_first_only or is_first_page)


# ---------------------------------------------------------------------------
# Tesseract (default)
# ---------------------------------------------------------------------------

class TesseractEngine(OCREngineBase):
    name = "tesseract"

    def __init__(
        self,
        languages: str | list[str] | None = None,
        dpi: int = 300,
        tesseract_path: str | None = None,
        use_preprocessing: bool = True,
        preprocessing_options: dict | None = None,
        skip_blank_pages: bool = False,
        exclude_header_footer: bool = False,
        header_ratio: float = DEFAULT_HEADER_RATIO,
        footer_ratio: float = DEFAULT_FOOTER_RATIO,
        header_first_only: bool = False,
        footer_first_only: bool = False,
    ):
        self.languages = normalize_tesseract_language_string(languages)
        self.preprocessing_options = self._normalize_preprocessing_options(preprocessing_options, default_dpi=dpi)
        self.dpi = self._normalize_dpi(self.preprocessing_options.get("dpi", dpi))
        self.use_preprocessing = use_preprocessing
        self.skip_blank_pages = bool(skip_blank_pages or self.preprocessing_options.get("skip_blank_pages"))
        self.exclude_header_footer = exclude_header_footer
        self.header_ratio = header_ratio
        self.footer_ratio = footer_ratio
        self.header_first_only = bool(header_first_only)
        self.footer_first_only = bool(footer_first_only)
        os.environ["PYTHONUTF8"] = "1"
        # Cu paralelism pe pagini/fișiere, un proces tesseract per nucleu bate
        # puține procese cu OpenMP intern. Se setează o singură dată (setdefault).
        _limit_tesseract_omp_threads()

        path = tesseract_path or find_tesseract()
        if path:
            import pytesseract
            pytesseract.pytesseract.tesseract_cmd = path

    @staticmethod
    def _normalize_dpi(value) -> int:
        try:
            dpi = int(value)
        except (TypeError, ValueError):
            dpi = 300
        return max(120, min(600, dpi))

    @classmethod
    def _normalize_preprocessing_options(cls, options: dict | None, *, default_dpi: int = 300) -> dict:
        raw = options if isinstance(options, dict) else {}
        def _int_opt(*keys, default=0):
            for key in keys:
                if key in raw:
                    try:
                        return int(raw.get(key))
                    except (TypeError, ValueError):
                        return default
            return default
        def _float_opt(*keys, default=0.0):
            for key in keys:
                if key in raw:
                    try:
                        return float(raw.get(key))
                    except (TypeError, ValueError):
                        return default
            return default

        # denoise_level: acceptă string ("light"/"medium"/"strong") sau int (3–30)
        raw_level = raw.get("denoise_level", raw.get("denoiseLevel"))
        if raw_level is None:
            denoise_level = 5  # default h
        elif isinstance(raw_level, (int, float)):
            denoise_level = max(3, min(30, int(raw_level)))
        elif isinstance(raw_level, str):
            mapping = {"light": 5, "medium": 12, "strong": 22}
            try:
                key = raw_level.strip().lower()
                denoise_level = mapping[key] if key in mapping else max(3, min(30, int(key)))
            except (ValueError, TypeError):
                denoise_level = 5
        else:
            denoise_level = 5

        return {
            "auto_rotate": bool(raw.get("auto_rotate", raw.get("autoRotate", True))),
            "auto_crop": bool(raw.get("auto_crop", raw.get("autoCrop", False))),
            "remove_punch_holes": bool(raw.get("remove_punch_holes", raw.get("removePunchHoles", False))),
            "deskew": bool(raw.get("deskew", True)),
            "denoise": bool(raw.get("denoise", True)),
            "denoise_level": denoise_level,
            "denoise_method": str(raw.get("denoise_method", raw.get("denoiseMethod", "auto")) or "auto"),
            "binarize": bool(raw.get("binarize", True)),
            "binarize_method": str(raw.get("binarize_method", raw.get("binarizeMethod", "adaptive")) or "adaptive"),
            "adaptive_block_size": _int_opt("adaptive_block_size", "adaptiveBlockSize", default=31),
            "adaptive_c": _int_opt("adaptive_c", "adaptiveC", default=15),
            "clahe": bool(raw.get("clahe", False)),
            "clahe_clip_limit": _float_opt("clahe_clip_limit", "claheClipLimit", default=2.0),
            "sharpen": bool(raw.get("sharpen", False)),
            "sharpen_strength": _float_opt("sharpen_strength", "sharpenStrength", default=1.0),
            "illum_norm": bool(raw.get("illum_norm", raw.get("illumNorm", False))),
            "morph_open": bool(raw.get("morph_open", raw.get("morphOpen", False))),
            "morph_open_kernel": _int_opt("morph_open_kernel", "morphOpenKernel", default=2),
            "morph_repair": bool(raw.get("morph_repair", raw.get("morphRepair", False))),
            "morph_repair_kernel": _int_opt("morph_repair_kernel", "morphRepairKernel", default=2),
            "upscale": _float_opt("upscale", default=1.0),
            "detect_tables": bool(raw.get("detect_tables", raw.get("tableDetect", False))),
            "detect_figures": bool(raw.get("detect_figures", raw.get("figureDetect", False))),
            "detect_stamps": bool(raw.get("detect_stamps", raw.get("stampDetect", False))),
            "remove_stamps": bool(raw.get("remove_stamps", raw.get("removeStamps", False))),
            "skip_blank_pages": bool(raw.get("skip_blank_pages", raw.get("skipBlankPages", False))),
            "dpi": cls._normalize_dpi(raw.get("dpi", default_dpi)),
        }

    def _prepare_image(self, img):
        """Apply preprocessing. Returns (img, table_regions, figure_regions, stamp_regions)."""
        from .preprocessing import (
            TableRegion, FigureRegion, StampRegion, preprocess_and_detect_tables,
        )
        if not _image_preparation_requested(self):
            return img, [], [], []
        opts = self.preprocessing_options
        if opts.get("detect_tables") or opts.get("detect_figures") or opts.get("detect_stamps") or opts.get("remove_stamps"):
            return preprocess_and_detect_tables(
                img,
                apply_filters=self.use_preprocessing,
                auto_rotate=opts["auto_rotate"],
                auto_crop=opts["auto_crop"],
                remove_punch_holes=opts["remove_punch_holes"],
                deskew=opts["deskew"],
                denoise=opts["denoise"],
                binarize=opts["binarize"],
                denoise_level=opts["denoise_level"],
                denoise_method=opts["denoise_method"],
                binarize_method=opts["binarize_method"],
                adaptive_block_size=opts["adaptive_block_size"],
                adaptive_c=opts["adaptive_c"],
                clahe=opts["clahe"],
                clahe_clip_limit=opts["clahe_clip_limit"],
                sharpen=opts["sharpen"],
                sharpen_strength=opts["sharpen_strength"],
                illum_norm=opts["illum_norm"],
                morph_open=opts["morph_open"],
                morph_open_kernel=opts["morph_open_kernel"],
                morph_repair=opts["morph_repair"],
                morph_repair_kernel=opts["morph_repair_kernel"],
                upscale=opts["upscale"],
                detect_tables=opts.get("detect_tables", False),
                detect_figures=opts.get("detect_figures", False),
                detect_stamps=opts.get("detect_stamps", False),
                remove_stamps_flag=opts.get("remove_stamps", False),
            )
        return preprocess_for_ocr(
            img,
            auto_rotate=opts["auto_rotate"],
            auto_crop=opts["auto_crop"],
            remove_punch_holes=opts["remove_punch_holes"],
            deskew=opts["deskew"],
            denoise=opts["denoise"],
            binarize=opts["binarize"],
            denoise_level=opts["denoise_level"],
            denoise_method=opts["denoise_method"],
            binarize_method=opts["binarize_method"],
            adaptive_block_size=opts["adaptive_block_size"],
            adaptive_c=opts["adaptive_c"],
            clahe=opts["clahe"],
            clahe_clip_limit=opts["clahe_clip_limit"],
            sharpen=opts["sharpen"],
            sharpen_strength=opts["sharpen_strength"],
            illum_norm=opts["illum_norm"],
            morph_open=opts["morph_open"],
            morph_open_kernel=opts["morph_open_kernel"],
            morph_repair=opts["morph_repair"],
            morph_repair_kernel=opts["morph_repair_kernel"],
            upscale=opts["upscale"],
        ), [], [], []

    @property
    def available(self) -> bool:
        return find_tesseract() is not None

    def _ocr_text_page(self, pdf_path: str, page_idx: int, img) -> str:
        """OCR text-only pentru o singură pagină (worker paralelizabil)."""
        import pytesseract
        manual_regions = _load_manual_preprocess_regions(pdf_path, page_idx)
        if any(str(r.get("type", "")).lower() == "table" for r in manual_regions):
            # The paged path excludes table words from the body and merges the
            # reconstructed table in geometric reading order.
            _page, text = self._ocr_paged_page(pdf_path, page_idx, page_idx, img)
            return text
        img, _tr, _fr, _sr = self._prepare_image(img)
        manual_regions = _manual_regions_for_image(manual_regions, img)
        img = _apply_manual_non_text_regions(
            img,
            manual_regions,
            remove_stamps=bool(self.preprocessing_options.get("remove_stamps")),
        )
        if _should_skip_blank_page(img, self.skip_blank_pages):
            return ""
        if self.exclude_header_footer:
            # Filtrează geometric: reconstruim textul doar din cuvintele care
            # NU sunt în zona header/footer. Folosim image_to_data cu bbox-uri.
            page_text = self._ocr_with_hf_exclusion(img, page_idx)
        else:
            raw = pytesseract.image_to_string(
                img,
                lang=self.languages,
                config="--oem 1 --psm 3",
                output_type=pytesseract.Output.BYTES,
            )
            page_text = raw.decode("utf-8", errors="replace").strip()
        return page_text

    def process_pdf(self, pdf_path: str) -> str:
        total_pages = _count_input_pages(pdf_path)
        page_texts = _ocr_pages_parallel(
            _iter_pages_as_images(pdf_path, self.dpi),
            lambda page_idx, img: self._ocr_text_page(pdf_path, page_idx, img),
            total=total_pages,
            progress=self._notify_progress,
        )
        return "\n\n".join(t for t in page_texts if t)

    def _ocr_with_hf_exclusion(self, img, page_number: int | None = None) -> str:
        """OCR cu filtru geometric pentru header/footer. Rulează image_to_data,
        filtrează cuvintele din top/bottom margin, reasamblează text per linie."""
        import pytesseract
        if _should_skip_blank_page(img, self.skip_blank_pages):
            return ""
        page_height = img.height
        data = pytesseract.image_to_data(
            img, lang=self.languages,
            config="--oem 1 --psm 3",
            output_type=pytesseract.Output.DICT,
        )
        # Grupează cuvintele pe (block, par, line) și filtrează după bbox
        n = len(data["text"])
        lines_acc: dict[tuple[int, int, int], list[tuple[int, int, int, int, str]]] = {}
        for i in range(n):
            txt = (data["text"][i] or "").strip()
            if not txt:
                continue
            y = int(data["top"][i])
            h = int(data["height"][i])
            w = int(data["width"][i])
            if _in_header_footer_zone(y, y + h, page_height,
                                      self.header_ratio, self.footer_ratio,
                                      page_number, self.header_first_only, self.footer_first_only):
                continue
            key = (data["block_num"][i], data["par_num"][i], data["line_num"][i])
            x = int(data["left"][i])
            lines_acc.setdefault(key, []).append((x, y, w, h, txt))
        # Reasamblare: fiecare linie = cuvinte sortate după x; paragrafe separate
        # prin newline dublu între block diferit.
        line_items: list[dict] = []
        for (block, par, line), words in lines_acc.items():
            words.sort(key=lambda w: w[0])
            line_text = " ".join(w[4] for w in words)
            xs = [w[0] for w in words]
            ys = [w[1] for w in words]
            x2s = [w[0] + w[2] for w in words]
            y2s = [w[1] + w[3] for w in words]
            x0, y0 = min(xs), min(ys)
            line_items.append({
                "bbox": [x0, y0, max(1, max(x2s) - x0), max(1, max(y2s) - y0)],
                "text": line_text,
                "_block_par": (block, par),
                "_key": (block, par, line),
            })
        line_items = order_layout_items(line_items, img.width, img.height)

        prev_block_par: tuple[int, int] | None = None
        out_lines: list[str] = []
        for item in line_items:
            line_text = item["text"]
            this_bp = item["_block_par"]
            if prev_block_par is not None and this_bp != prev_block_par:
                out_lines.append("")  # paragraf nou
            out_lines.append(line_text)
            prev_block_par = this_bp
        return "\n".join(out_lines).strip()

    def process_pdf_structured(self, pdf_path: str) -> list[tuple[str, float]]:
        import pytesseract
        _para_sep = re.compile(r"\n\s*\n")

        paragraphs: list[tuple[str, float]] = []
        total_pages = _count_input_pages(pdf_path)
        for page_idx, img in enumerate(_iter_pages_as_images(pdf_path, self.dpi), start=1):
            img, _tr, _fr, _sr = self._prepare_image(img)
            manual_regions = _manual_regions_for_image(_load_manual_preprocess_regions(pdf_path, page_idx), img)
            img = _apply_manual_non_text_regions(
                img,
                manual_regions,
                remove_stamps=bool(self.preprocessing_options.get("remove_stamps")),
            )
            manual_table_regions = [
                r for r in manual_regions
                if str(r.get("type", "")).lower() == "table"
            ]
            manual_table_bboxes = []
            if _should_skip_blank_page(img, self.skip_blank_pages):
                self._notify_progress(page_idx, total_pages, "OCR")
                continue
            page_height = img.height

            manual_items = []
            for region in manual_table_regions:
                table_text = _ocr_manual_table_region(img, region, self.languages)
                if table_text:
                    bbox = _region_percent_to_bbox(region, img.width, img.height)
                    manual_table_bboxes.append(bbox)
                    manual_items.append({"bbox": list(bbox), "text": table_text, "kind": "table", "_avg_h": 0.0})

            data = pytesseract.image_to_data(
                img, lang=self.languages,
                config="--oem 1 --psm 3",
                output_type=pytesseract.Output.DICT,
            )
            # Grupează cuvinte pe (block, par, line), opțional filtrează h/f
            n = len(data["text"])
            # line_data: (block, par, line) -> list of (x, y, w, h, word)
            line_data: dict[tuple[int, int, int], list[tuple[int, int, int, int, str]]] = {}
            for i in range(n):
                txt = (data["text"][i] or "").strip()
                if not txt:
                    continue
                y = int(data["top"][i])
                h = int(data["height"][i])
                if h <= 0:
                    continue
                x = int(data["left"][i])
                w = int(data["width"][i])
                if manual_table_bboxes and _bbox_overlap_ratio((x, y, w, h), manual_table_bboxes) > 0.5:
                    continue
                if self.exclude_header_footer and _in_header_footer_zone(
                    y, y + h, page_height, self.header_ratio, self.footer_ratio,
                    page_idx, self.header_first_only, self.footer_first_only
                ):
                    continue
                key = (data["block_num"][i], data["par_num"][i], data["line_num"][i])
                line_data.setdefault(key, []).append((x, y, w, h, txt))

            if not line_data:
                paragraphs.extend((item["text"], item["_avg_h"]) for item in order_layout_items(manual_items, img.width, img.height))
                self._notify_progress(page_idx, total_pages, "OCR")
                continue

            # Reasamblare paragrafe + heights per grup (block, par)
            para_groups: dict[tuple[int, int], dict] = {}
            for (block, par, line), words in line_data.items():
                words.sort(key=lambda w: w[0])
                line_text = " ".join(w[4] for w in words)
                heights = [w[3] for w in words]
                xs = [w[0] for w in words]
                ys = [w[1] for w in words]
                x2s = [w[0] + w[2] for w in words]
                y2s = [w[1] + w[3] for w in words]
                g = para_groups.setdefault((block, par), {"lines": [], "heights": [], "xs": [], "ys": [], "x2s": [], "y2s": []})
                g["lines"].append((line, line_text))
                g["heights"].extend(heights)
                g["xs"].extend(xs)
                g["ys"].extend(ys)
                g["x2s"].extend(x2s)
                g["y2s"].extend(y2s)

            paragraph_items: list[dict] = list(manual_items)
            for (block, par), g in para_groups.items():
                g["lines"].sort(key=lambda li: li[0])
                para_text = " ".join(lt for _, lt in g["lines"])
                avg_h = sum(g["heights"]) / len(g["heights"]) if g["heights"] else 0.0
                x0 = min(g["xs"]) if g["xs"] else 0
                y0 = min(g["ys"]) if g["ys"] else 0
                x1 = max(g["x2s"]) if g["x2s"] else x0 + 1
                y1 = max(g["y2s"]) if g["y2s"] else y0 + 1
                paragraph_items.append({
                    "bbox": [x0, y0, max(1, x1 - x0), max(1, y1 - y0)],
                    "text": para_text,
                    "_avg_h": avg_h,
                    "_key": (block, par),
                })

            for item in order_layout_items(paragraph_items, img.width, img.height):
                paragraphs.append((item["text"], item["_avg_h"]))
            self._notify_progress(page_idx, total_pages, "OCR")
        return paragraphs

    def _ocr_paged_page(
        self, pdf_path: str, page_idx: int, orig_page: int, img
    ) -> tuple["PageOCR", str]:
        """OCR cu bbox-uri pentru o singură pagină (worker paralelizabil).

        Întoarce `(PageOCR, page_text)`; pentru pagini goale, un PageOCR gol
        și text "".
        """
        import pytesseract

        img, table_regions, figure_regions, stamp_regions = self._prepare_image(img)
        manual_regions = _manual_regions_for_image(_load_manual_preprocess_regions(pdf_path, orig_page), img)
        img = _apply_manual_non_text_regions(
            img,
            manual_regions,
            remove_stamps=bool(self.preprocessing_options.get("remove_stamps")),
        )
        manual_table_regions = [
            r for r in manual_regions
            if str(r.get("type", "")).lower() == "table"
        ]
        manual_table_bboxes = []

        if _should_skip_blank_page(img, self.skip_blank_pages):
            return _map_page_to_source(PageOCR(
                skipped_blank=True,
                page=page_idx,
                original_page=orig_page,
                rotation_applied=0,
                width_px=img.width,
                height_px=img.height,
                geometry_transformed=bool(img.info.get("batchocr_geometry_transformed")),
                paragraphs=[],
                words=[],
            ), img), ""

        data = pytesseract.image_to_data(
            img,
            lang=self.languages,
            config="--oem 1 --psm 3",
            output_type=pytesseract.Output.DICT,
        )

        words: list[dict] = []
        para_word_map: dict[tuple[int, int], list[dict]] = {}
        paragraphs: list[dict] = []
        for idx, region in enumerate(manual_table_regions):
            table_text = _ocr_manual_table_region(img, region, self.languages)
            if not table_text:
                continue
            x, y, w, h = _region_percent_to_bbox(region, img.width, img.height)
            manual_table_bboxes.append((x, y, w, h))
            paragraphs.append({
                "id": f"p{page_idx}_manual_table_{idx}",
                "bbox": [x, y, w, h],
                "text": table_text,
                "kind": "table",
            })
        n = len(data["text"])
        for j in range(n):
            t = (data["text"][j] or "").strip()
            if not t:
                continue
            x = int(data["left"][j])
            y = int(data["top"][j])
            w = int(data["width"][j])
            h = int(data["height"][j])
            if h <= 0 or w <= 0:
                continue
            if manual_table_bboxes and _bbox_overlap_ratio((x, y, w, h), manual_table_bboxes) > 0.5:
                continue
            if self.exclude_header_footer and _in_header_footer_zone(
                y, y + h, img.height, self.header_ratio, self.footer_ratio,
                orig_page, self.header_first_only, self.footer_first_only
            ):
                continue
            block_num = int(data["block_num"][j])
            par_num = int(data["par_num"][j])
            try:
                confidence = float(data.get("conf", ["-1"])[j])
            except Exception:
                confidence = -1.0
            para_id = f"p{page_idx}_p{block_num}_{par_num}"
            wid = f"p{page_idx}_w{len(words)}"
            word = {
                "id": wid,
                "para_id": para_id,
                "bbox": [x, y, w, h],
                "text": t,
                "confidence": confidence,
                "conf": round(max(0.0, min(1.0, confidence / 100.0)), 3) if confidence >= 0 else None,
            }
            words.append(word)
            para_word_map.setdefault((block_num, par_num), []).append(word)

        for (block_num, par_num), pws in para_word_map.items():
            xs = [pw["bbox"][0] for pw in pws]
            ys = [pw["bbox"][1] for pw in pws]
            x2s = [pw["bbox"][0] + pw["bbox"][2] for pw in pws]
            y2s = [pw["bbox"][1] + pw["bbox"][3] for pw in pws]
            x0, y0 = min(xs), min(ys)
            pw, ph = max(x2s) - x0, max(y2s) - y0
            text = " ".join(pw["text"] for pw in pws)

            # Determină kind: verifică overlap cu table/figure regions
            kind = "paragraph"
            if table_regions:
                overlap = _bbox_overlap_ratio((x0, y0, pw, ph), table_regions)
                if overlap > 0.35:
                    md = _words_to_markdown_table(pws)
                    if md:
                        text = md
                        kind = "table"
            if kind == "paragraph" and figure_regions:
                overlap = _bbox_overlap_ratio((x0, y0, pw, ph), figure_regions)
                if overlap > 0.4:
                    kind = "figure"
                    text = f"[FIGURĂ: {pw}×{ph}px]"
            if kind == "paragraph" and stamp_regions:
                overlap = _bbox_overlap_ratio((x0, y0, pw, ph), stamp_regions)
                if overlap > 0.3:
                    kind = "stamp"
                    text = "[ȘTAMPILĂ]"
            if kind == "paragraph" and _is_markdown_table_text(text):
                kind = "table"

            valid_confs = [pw["conf"] for pw in pws if isinstance(pw.get("conf"), (int, float))]
            para_conf = round(sum(valid_confs) / len(valid_confs), 3) if valid_confs else None
            low_conf_words = [
                pw["text"] for pw in pws
                if isinstance(pw.get("conf"), (int, float)) and pw["conf"] < 0.75
            ]
            para_entry = {
                "id": f"p{page_idx}_p{block_num}_{par_num}",
                "bbox": [x0, y0, pw, ph],
                "text": text,
                "kind": kind,
            }
            if para_conf is not None:
                para_entry["conf"] = para_conf
            if low_conf_words:
                para_entry["low_conf_words"] = low_conf_words
            paragraphs.append(para_entry)

        paragraphs = order_layout_items(paragraphs, img.width, img.height)
        page_text = "\n".join(pa["text"] for pa in paragraphs)
        page = PageOCR(
            page=page_idx,
            original_page=orig_page,
            rotation_applied=0,
            width_px=img.width,
            height_px=img.height,
            geometry_transformed=bool(img.info.get("batchocr_geometry_transformed")),
            paragraphs=paragraphs,
            words=words,
            table_regions=_serialize_regions(table_regions),
            figure_regions=_serialize_regions(figure_regions),
            stamp_regions=_serialize_regions(stamp_regions),
        )
        return _map_page_to_source(page, img), page_text

    def process_pdf_paged(self, pdf_path: str, page_map: list[int] | None = None) -> "PagedOCRResult":
        """Per-page OCR with word + paragraph bboxes (for preview sidecar).

        Coordinates are in image pixels at `self.dpi`. Paragraph bboxes are
        computed as the tight bounding box over their member words. Words
        inside the exclude-header/footer zone (when enabled) are filtered out.

        Paginile sunt OCR-izate în paralel (mărginit de bugetul global de CPU),
        dar rezultatul rămâne în ordinea paginilor.
        """
        total_pages = _count_input_pages(pdf_path)

        def worker(page_idx: int, img):
            i = page_idx - 1
            orig_page = page_map[i] if page_map and i < len(page_map) else page_idx
            return self._ocr_paged_page(pdf_path, page_idx, orig_page, img)

        page_results = _ocr_pages_parallel(
            _iter_pages_as_images(pdf_path, self.dpi),
            worker,
            total=total_pages,
            progress=self._notify_progress,
        )
        pages = [pr[0] for pr in page_results]
        texts = [pr[1] for pr in page_results if pr[1]]
        return PagedOCRResult(
            text="\n\n".join(t for t in texts if t),
            pages=pages,
        )

    def _render_page(self, page):
        from PIL import Image
        scale = self.dpi / 72.0
        mat = fitz.Matrix(scale, scale)
        pix = page.get_pixmap(matrix=mat)
        mode = "RGBA" if pix.alpha else "RGB"
        return Image.frombytes(mode, (pix.width, pix.height), pix.samples)




# ---------------------------------------------------------------------------
# Asamblare comună linii → paragrafe pentru motoare line-based (OS Native, RapidOCR)
# ---------------------------------------------------------------------------

def _assemble_lines_to_page(
    lines: list[dict],
    *,
    width: int,
    height: int,
    page_idx: int,
    exclude_header_footer: bool = False,
    header_ratio: float = DEFAULT_HEADER_RATIO,
    footer_ratio: float = DEFAULT_FOOTER_RATIO,
    header_first_only: bool = False,
    footer_first_only: bool = False,
    blocked_bboxes: list[tuple[int, int, int, int]] | None = None,
    source_page: int | None = None,
) -> tuple[str, list[tuple[str, float]], list[dict], list[dict]]:
    """Ordonează liniile (inclusiv pe 2+ coloane) și le grupează în paragrafe.

    Returnează (page_text, structured_paras, paragraphs_dicts, words_dicts).
    """
    usable: list[dict] = []
    blocked = blocked_bboxes or []
    for raw in lines or []:
        text = str(raw.get("text") or "").strip()
        bbox = raw.get("bbox")
        if not text or not isinstance(bbox, (list, tuple)) or len(bbox) < 4:
            continue
        x, y, w, h = [int(round(float(v))) for v in bbox[:4]]
        w = max(1, w)
        h = max(1, h)
        if exclude_header_footer and _in_header_footer_zone(
            y,
            y + h,
            height,
            header_ratio,
            footer_ratio,
            source_page if source_page is not None else page_idx,
            header_first_only,
            footer_first_only,
        ):
            continue
        if blocked and _bbox_overlap_ratio((x, y, w, h), blocked) > 0.5:
            continue
        usable.append({
            "text": text,
            "bbox": [x, y, w, h],
            "kind": "paragraph",
            "words": list(raw.get("words") or []),
            "conf": raw.get("conf"),
        })

    if not usable:
        return "", [], [], []

    ordered = order_layout_items(usable, float(max(1, width)), float(max(1, height)))

    heights = sorted(item["bbox"][3] for item in ordered)
    median_h = float(heights[len(heights) // 2]) if heights else 20.0
    median_h = max(6.0, median_h)

    groups: list[list[dict]] = [[]]
    prev_box: list[int] | None = None
    for item in ordered:
        box = item["bbox"]
        should_break = False
        if prev_box is not None:
            gap_y = box[1] - (prev_box[1] + prev_box[3])
            # Salt în sus (schimbare coloană) sau spațiu vertical clar între paragrafe
            if gap_y < -0.5 * median_h or gap_y > 0.75 * median_h:
                should_break = True
            elif abs(box[0] - prev_box[0]) > 2.5 * median_h and gap_y > 0.15 * median_h:
                should_break = True
            elif abs(box[0] - prev_box[0]) > max(width * 0.28, 6.0 * median_h):
                should_break = True
        if should_break and groups[-1]:
            groups.append([])
        groups[-1].append(item)
        prev_box = box

    structured: list[tuple[str, float]] = []
    paragraphs: list[dict] = []
    words_out: list[dict] = []
    text_parts: list[str] = []

    for p_idx, grp in enumerate(groups):
        if not grp:
            continue
        para_text = "\n".join(it["text"] for it in grp).strip()
        if not para_text:
            continue
        min_x = min(it["bbox"][0] for it in grp)
        min_y = min(it["bbox"][1] for it in grp)
        max_x = max(it["bbox"][0] + it["bbox"][2] for it in grp)
        max_y = max(it["bbox"][1] + it["bbox"][3] for it in grp)
        avg_h = sum(it["bbox"][3] for it in grp) / len(grp)
        para_id = f"p{page_idx}_p{p_idx}"
        grp_confs = [float(it["conf"]) for it in grp if isinstance(it.get("conf"), (int, float))]
        para_dict = {
            "id": para_id,
            "bbox": [min_x, min_y, max(1, max_x - min_x), max(1, max_y - min_y)],
            "text": para_text,
            "kind": "paragraph",
        }
        if grp_confs:
            para_dict["conf"] = round(sum(grp_confs) / len(grp_confs), 3)
        paragraphs.append(para_dict)
        structured.append((para_text, float(avg_h)))
        text_parts.append(para_text)
        for it in grp:
            for w in it.get("words") or []:
                wt = str(w.get("text") or "").strip()
                wb = w.get("bbox")
                if wt and isinstance(wb, (list, tuple)) and len(wb) >= 4:
                    words_out.append({
                        "text": wt,
                        "bbox": [int(round(float(v))) for v in wb[:4]],
                        "para_id": para_id,
                    })

    return "\n\n".join(text_parts), structured, paragraphs, words_out


def _merge_page_tables(paragraphs, structured, manual_paras, auto_tables, auto_bboxes, *, page_idx, width, height):
    """Keep table and body outputs in the same geometric reading order."""
    heights = {p["id"]: item[1] for p, item in zip(paragraphs, structured)}
    paragraphs = list(paragraphs) + list(manual_paras)
    for idx, (text, bbox) in enumerate(zip(auto_tables, auto_bboxes)):
        paragraphs.append({
            "id": f"p{page_idx}_autotbl{idx}", "bbox": list(bbox),
            "text": text, "kind": "table",
        })
    paragraphs = order_layout_items(paragraphs, width, height)
    structured = [(p["text"], heights.get(p["id"], 10.0)) for p in paragraphs]
    return "\n\n".join(p["text"] for p in paragraphs if p["text"]), structured, paragraphs


# ---------------------------------------------------------------------------
# OS Native OCR — Apple Vision (macOS) / Windows WinRT OCR (Windows)
# ---------------------------------------------------------------------------

_OS_NATIVE_LANGS_CACHE: list[str] | None = None
_OS_NATIVE_CACHE_LOCK = threading.Lock()

_WINRT_OCR_PS_SCRIPT = r"""
param([string]$InputJson)
$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
$OutputEncoding = [System.Text.Encoding]::UTF8
Add-Type -AssemblyName System.Runtime.WindowsRuntime
$null = [Windows.Storage.StorageFile, Windows.Storage, ContentType=WindowsRuntime]
$null = [Windows.Graphics.Imaging.BitmapDecoder, Windows.Graphics.Imaging, ContentType=WindowsRuntime]
$null = [Windows.Graphics.Imaging.SoftwareBitmap, Windows.Graphics.Imaging, ContentType=WindowsRuntime]
$null = [Windows.Media.Ocr.OcrEngine, Windows.Foundation, ContentType=WindowsRuntime]
$null = [Windows.Globalization.Language, Windows.Globalization, ContentType=WindowsRuntime]

$asTaskGeneric = ([System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object {
    $_.Name -eq 'AsTask' -and $_.GetParameters().Count -eq 1 -and $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncOperation`1'
})[0]

function Await-WinRT($op, $resultType) {
    $method = $asTaskGeneric.MakeGenericMethod($resultType)
    $task = $method.Invoke($null, @($op))
    $task.Wait()
    return $task.Result
}

$cfg = Get-Content -LiteralPath $InputJson -Raw -Encoding UTF8 | ConvertFrom-Json
$engine = $null
foreach ($tag in $cfg.languages) {
    try {
        $lang = [Windows.Globalization.Language]::new($tag)
        if ([Windows.Media.Ocr.OcrEngine]::IsLanguageSupported($lang)) {
            $engine = [Windows.Media.Ocr.OcrEngine]::TryCreateFromLanguage($lang)
            if ($null -ne $engine) { break }
        }
    } catch {}
}
if ($null -eq $engine) {
    $engine = [Windows.Media.Ocr.OcrEngine]::TryCreateFromUserProfileLanguages()
}
if ($null -eq $engine) {
    throw 'Nicio limbă Windows OCR nu este instalată în sistem.'
}

$pages = @()
foreach ($path in $cfg.images) {
    $file = Await-WinRT ([Windows.Storage.StorageFile]::GetFileFromPathAsync($path)) ([Windows.Storage.StorageFile])
    $stream = Await-WinRT ($file.OpenAsync([Windows.Storage.FileAccessMode]::Read)) ([Windows.Storage.Streams.IRandomAccessStream])
    try {
        $decoder = Await-WinRT ([Windows.Graphics.Imaging.BitmapDecoder]::CreateAsync($stream)) ([Windows.Graphics.Imaging.BitmapDecoder])
        $bitmap = Await-WinRT ($decoder.GetSoftwareBitmapAsync()) ([Windows.Graphics.Imaging.SoftwareBitmap])
        try {
            $res = Await-WinRT ($engine.RecognizeAsync($bitmap)) ([Windows.Media.Ocr.OcrResult])
            $lines = @()
            foreach ($ln in $res.Lines) {
                $words = @()
                $minX = [double]::PositiveInfinity; $minY = [double]::PositiveInfinity
                $maxX = 0.0; $maxY = 0.0
                foreach ($w in $ln.Words) {
                    $r = $w.BoundingRect
                    $wx = [int][Math]::Round($r.X); $wy = [int][Math]::Round($r.Y)
                    $ww = [int][Math]::Max(1, [Math]::Round($r.Width)); $wh = [int][Math]::Max(1, [Math]::Round($r.Height))
                    if ($r.X -lt $minX) { $minX = $r.X }
                    if ($r.Y -lt $minY) { $minY = $r.Y }
                    if (($r.X + $r.Width) -gt $maxX) { $maxX = $r.X + $r.Width }
                    if (($r.Y + $r.Height) -gt $maxY) { $maxY = $r.Y + $r.Height }
                    $words += [pscustomobject]@{ text = $w.Text; bbox = @($wx, $wy, $ww, $wh) }
                }
                if ($words.Count -gt 0) {
                    $lb = @([int][Math]::Round($minX), [int][Math]::Round($minY), [int][Math]::Max(1, [Math]::Round($maxX - $minX)), [int][Math]::Max(1, [Math]::Round($maxY - $minY)))
                } else {
                    $lb = @(0, 0, 1, 1)
                }
                $lines += [pscustomobject]@{ text = $ln.Text; bbox = $lb; words = $words }
            }
            $pages += [pscustomobject]@{ lines = $lines }
        } finally {
            $bitmap.Dispose()
        }
    } finally {
        $stream.Dispose()
    }
}
[pscustomobject]@{ language = $engine.RecognizerLanguage.LanguageTag; pages = $pages } | ConvertTo-Json -Depth 10 -Compress
"""


def os_native_platform_label() -> str:
    if sys.platform == "darwin":
        return "Apple Vision"
    if sys.platform == "win32":
        return "Windows OCR"
    return "OS Native"


def _find_windows_powershell() -> str | None:
    if sys.platform != "win32":
        return None
    for candidate in ("powershell.exe", "powershell"):
        found = shutil.which(candidate)
        if found:
            return found
    system_root = os.environ.get("SystemRoot") or r"C:\Windows"
    default_ps = Path(system_root) / "System32" / "WindowsPowerShell" / "v1.0" / "powershell.exe"
    return str(default_ps) if default_ps.is_file() else None


def _has_module(name: str) -> bool:
    try:
        return importlib.util.find_spec(name) is not None
    except (ImportError, ModuleNotFoundError, ValueError):
        return False


def _detect_os_native_backend() -> str | None:
    if sys.platform == "darwin":
        if _has_module("Vision") and _has_module("Quartz"):
            return "apple-vision"
        if _has_module("ocrmac"):
            return "ocrmac"
        return None
    if sys.platform == "win32":
        if _has_module("winrt.windows.media.ocr"):
            return "winrt-python"
        if _find_windows_powershell():
            return "winrt-powershell"
        return None
    return None


def list_os_native_languages(force_refresh: bool = False) -> list[str]:
    global _OS_NATIVE_LANGS_CACHE
    with _OS_NATIVE_CACHE_LOCK:
        if _OS_NATIVE_LANGS_CACHE is not None and not force_refresh:
            return list(_OS_NATIVE_LANGS_CACHE)

    langs: list[str] = []
    backend = _detect_os_native_backend()
    try:
        if backend == "apple-vision":
            import Vision  # type: ignore[import-not-found]
            req = Vision.VNRecognizeTextRequest.alloc().init()
            req.setRecognitionLevel_(Vision.VNRequestTextRecognitionLevelAccurate)
            supported = req.supportedRecognitionLanguagesAndReturnError_(None)
            if isinstance(supported, tuple):
                supported = supported[0]
            langs = [str(x) for x in (supported or []) if str(x).strip()]
        elif backend == "ocrmac":
            langs = ["ro-RO", "en-US", "fr-FR", "de-DE", "es-ES", "it-IT"]
        elif backend == "winrt-python":
            from winrt.windows.media.ocr import OcrEngine as _WinOcrEngine  # type: ignore[import-not-found]
            langs = [str(l.language_tag) for l in _WinOcrEngine.available_recognizer_languages]
        elif backend == "winrt-powershell":
            ps = _find_windows_powershell()
            if ps:
                cmd = (
                    "[void][Windows.Media.Ocr.OcrEngine, Windows.Foundation, ContentType=WindowsRuntime]; "
                    "[Windows.Media.Ocr.OcrEngine]::AvailableRecognizerLanguages | ForEach-Object { $_.LanguageTag }"
                )
                proc = subprocess.run(
                    [ps, "-NoProfile", "-NonInteractive", "-InputFormat", "None", "-Command", cmd],
                    stdin=subprocess.DEVNULL,
                    capture_output=True,
                    timeout=10,
                )
                if proc.returncode == 0:
                    raw = proc.stdout.decode("utf-8", errors="replace")
                    langs = [ln.strip() for ln in raw.splitlines() if ln.strip()]
    except Exception as exc:
        _log_engine_error("list_os_native_languages", exc)

    with _OS_NATIVE_CACHE_LOCK:
        _OS_NATIVE_LANGS_CACHE = list(langs)
    return langs


def os_native_info() -> dict:
    backend = _detect_os_native_backend()
    languages = list_os_native_languages() if backend else []
    has_ron = any(tag.lower().startswith("ro") for tag in languages)
    return {
        "platform": sys.platform,
        "label": os_native_platform_label(),
        "available": backend is not None and (bool(languages) or backend in {"apple-vision", "ocrmac"}),
        "backend": backend or "",
        "languages": languages,
        "has_ron": has_ron,
    }


class OSNativeEngine(OCREngineBase):
    """Motor OCR ultra-rapid folosind API-ul nativ al sistemului de operare:
    Apple Vision (macOS) sau Windows.Media.Ocr / WinRT (Windows)."""

    name = "os_native"

    def __init__(
        self,
        languages: str | list[str] | None = None,
        dpi: int = 300,
        use_preprocessing: bool = True,
        preprocessing_options: dict | None = None,
        skip_blank_pages: bool = False,
        exclude_header_footer: bool = False,
        header_ratio: float = DEFAULT_HEADER_RATIO,
        footer_ratio: float = DEFAULT_FOOTER_RATIO,
        header_first_only: bool = False,
        footer_first_only: bool = False,
    ):
        self.languages = normalize_ocr_languages(languages)
        self.bcp47_languages = normalize_bcp47_languages(self.languages)
        self.tesseract_languages = normalize_tesseract_language_string(self.languages)
        self.preprocessing_options = TesseractEngine._normalize_preprocessing_options(preprocessing_options, default_dpi=dpi)
        self.dpi = TesseractEngine._normalize_dpi(self.preprocessing_options.get("dpi", dpi))
        self.use_preprocessing = use_preprocessing
        self.skip_blank_pages = bool(skip_blank_pages or self.preprocessing_options.get("skip_blank_pages"))
        self.exclude_header_footer = exclude_header_footer
        self.header_ratio = header_ratio
        self.footer_ratio = footer_ratio
        self.header_first_only = bool(header_first_only)
        self.footer_first_only = bool(footer_first_only)

    @property
    def available(self) -> bool:
        return _detect_os_native_backend() is not None

    def _prepare_image(self, img):
        return TesseractEngine._prepare_image(self, img)

    def _ocr_image_apple_vision(self, img) -> list[dict]:
        import io
        backend = _detect_os_native_backend()
        w_px, h_px = img.size
        if backend == "apple-vision":
            import Vision  # type: ignore[import-not-found]
            import Quartz  # type: ignore[import-not-found]
            from Foundation import NSData  # type: ignore[import-not-found]

            buf = io.BytesIO()
            img.convert("RGB").save(buf, format="PNG")
            raw_bytes = buf.getvalue()
            ns_data = NSData.dataWithBytes_length_(raw_bytes, len(raw_bytes))
            src = Quartz.CGImageSourceCreateWithData(ns_data, None)
            cg_img = Quartz.CGImageSourceCreateImageAtIndex(src, 0, None)

            request = Vision.VNRecognizeTextRequest.alloc().init()
            request.setRecognitionLevel_(Vision.VNRequestTextRecognitionLevelAccurate)
            request.setUsesLanguageCorrection_(True)
            supported = list_os_native_languages()
            matched = [tag for tag in self.bcp47_languages if tag in supported] if supported else list(self.bcp47_languages)
            if matched:
                request.setRecognitionLanguages_(matched)
            if hasattr(request, "setAutomaticallyDetectsLanguage_"):
                request.setAutomaticallyDetectsLanguage_(True)

            handler = Vision.VNImageRequestHandler.alloc().initWithCGImage_options_(cg_img, None)
            ok, err = handler.performRequests_error_([request], None)
            if not ok and err is not None:
                raise RuntimeError(f"Apple Vision OCR error: {err}")

            lines: list[dict] = []
            for obs in request.results() or []:
                cands = obs.topCandidates_(1)
                if not cands:
                    continue
                txt = str(cands[0].string() or "").strip()
                if not txt:
                    continue
                box = obs.boundingBox()
                x = int(round(box.origin.x * w_px))
                bw = max(1, int(round(box.size.width * w_px)))
                bh = max(1, int(round(box.size.height * h_px)))
                y = int(round((1.0 - (box.origin.y + box.size.height)) * h_px))
                conf_val = None
                try:
                    if hasattr(cands[0], "confidence"):
                        conf_val = round(max(0.0, min(1.0, float(cands[0].confidence()))), 3)
                except Exception:
                    conf_val = None
                lines.append({"text": txt, "bbox": [x, y, bw, bh], "words": [], "conf": conf_val})
            return lines

        # Fallback: ocrmac
        from ocrmac import ocrmac as _ocrmac  # type: ignore[import-not-found]
        annotations = _ocrmac.OCR(
            img.convert("RGB"),
            recognition_level="accurate",
            language_preference=self.bcp47_languages,
        ).recognize()
        lines = []
        for item in annotations or []:
            if len(item) < 3:
                continue
            txt, conf_raw, norm_box = item[0], item[1], item[2]
            txt = str(txt or "").strip()
            if not txt:
                continue
            bx, by, bw, bh = norm_box
            x = int(round(bx * w_px))
            y = int(round((1.0 - (by + bh)) * h_px))
            try:
                conf_val = round(max(0.0, min(1.0, float(conf_raw))), 3) if conf_raw is not None else None
            except (TypeError, ValueError):
                conf_val = None
            lines.append({
                "text": txt,
                "bbox": [x, y, max(1, int(round(bw * w_px))), max(1, int(round(bh * h_px)))],
                "words": [],
                "conf": conf_val,
            })
        return lines

    def _ocr_images_winrt_python(self, images: list) -> list[list[dict]]:
        import asyncio
        import io
        from winrt.windows.globalization import Language  # type: ignore[import-not-found]
        from winrt.windows.graphics.imaging import BitmapDecoder  # type: ignore[import-not-found]
        from winrt.windows.media.ocr import OcrEngine as _WinOcrEngine  # type: ignore[import-not-found]
        from winrt.windows.storage.streams import DataWriter, InMemoryRandomAccessStream  # type: ignore[import-not-found]

        async def _run():
            engine = None
            for tag in self.bcp47_languages:
                try:
                    lang = Language(tag)
                    if _WinOcrEngine.is_language_supported(lang):
                        engine = _WinOcrEngine.try_create_from_language(lang)
                        if engine is not None:
                            break
                except Exception:
                    pass
            if engine is None:
                engine = _WinOcrEngine.try_create_from_user_profile_languages()
            if engine is None:
                raise RuntimeError("Nicio limbă Windows OCR nu este instalată în sistem.")

            out_pages: list[list[dict]] = []
            for img in images:
                buf = io.BytesIO()
                img.convert("RGB").save(buf, format="PNG")
                stream = InMemoryRandomAccessStream()
                writer = DataWriter(stream)
                writer.write_bytes(buf.getvalue())
                await writer.store_async()
                await writer.flush_async()
                stream.seek(0)
                decoder = await BitmapDecoder.create_async(stream)
                bitmap = await decoder.get_software_bitmap_async()
                res = await engine.recognize_async(bitmap)
                lines: list[dict] = []
                for ln in res.lines:
                    words: list[dict] = []
                    xs: list[float] = []
                    ys: list[float] = []
                    x2s: list[float] = []
                    y2s: list[float] = []
                    for w in ln.words:
                        r = w.bounding_rect
                        wx, wy = int(round(r.x)), int(round(r.y))
                        ww, wh = max(1, int(round(r.width))), max(1, int(round(r.height)))
                        xs.append(r.x)
                        ys.append(r.y)
                        x2s.append(r.x + r.width)
                        y2s.append(r.y + r.height)
                        words.append({"text": str(w.text), "bbox": [wx, wy, ww, wh]})
                    if xs:
                        lb = [
                            int(round(min(xs))),
                            int(round(min(ys))),
                            max(1, int(round(max(x2s) - min(xs)))),
                            max(1, int(round(max(y2s) - min(ys)))),
                        ]
                    else:
                        lb = [0, 0, 1, 1]
                    lines.append({"text": str(ln.text), "bbox": lb, "words": words})
                out_pages.append(lines)
            return out_pages

        return asyncio.run(_run())

    def _ocr_images_winrt_powershell(self, images: list) -> list[list[dict]]:
        ps = _find_windows_powershell()
        if not ps:
            raise RuntimeError("PowerShell nu a fost găsit pentru Windows OCR.")
        with tempfile.TemporaryDirectory(prefix="batchocr_winrt_") as td:
            td_path = Path(td)
            ps_path = td_path / "winrt_ocr.ps1"
            cfg_path = td_path / "cfg.json"
            ps_path.write_text(_WINRT_OCR_PS_SCRIPT, encoding="utf-8")
            img_paths: list[str] = []
            for idx, img in enumerate(images):
                p = td_path / f"page_{idx:04d}.png"
                img.convert("RGB").save(p, format="PNG")
                img_paths.append(str(p))
            cfg_path.write_text(
                json.dumps({"languages": self.bcp47_languages, "images": img_paths}, ensure_ascii=False),
                encoding="utf-8",
            )
            proc = subprocess.run(
                [ps, "-NoProfile", "-NonInteractive", "-InputFormat", "None", "-ExecutionPolicy", "Bypass", "-File", str(ps_path), str(cfg_path)],
                stdin=subprocess.DEVNULL,
                capture_output=True,
                timeout=max(60, 15 * len(images)),
            )
            stdout = proc.stdout.decode("utf-8", errors="replace").strip()
            stderr = proc.stderr.decode("utf-8", errors="replace").strip()
            if proc.returncode != 0:
                raise RuntimeError(f"Windows OCR a eșuat: {stderr or stdout or proc.returncode}")
            payload = json.loads(stdout) if stdout else {}
            raw_pages = payload.get("pages")
            if isinstance(raw_pages, dict):
                raw_pages = [raw_pages]
            out: list[list[dict]] = []
            for p in (raw_pages or []):
                raw_lines = p.get("lines") if isinstance(p, dict) else []
                if isinstance(raw_lines, dict):
                    raw_lines = [raw_lines]
                clean_lines: list[dict] = []
                for ln in (raw_lines or []):
                    if not isinstance(ln, dict):
                        continue
                    raw_words = ln.get("words") or []
                    if isinstance(raw_words, dict):
                        raw_words = [raw_words]
                    clean_lines.append({
                        "text": str(ln.get("text") or ""),
                        "bbox": ln.get("bbox") or [0, 0, 1, 1],
                        "words": [w for w in raw_words if isinstance(w, dict)],
                    })
                out.append(clean_lines)
            return out

    def _get_winrt_max_image_dimension(self, backend: str) -> int:
        cached = getattr(self, "_winrt_image_limit", None)
        if cached is not None:
            return cached
        if backend == "winrt-python":
            from winrt.windows.media.ocr import OcrEngine as _WinOcrEngine
            limit = int(_WinOcrEngine.max_image_dimension)
        else:
            ps = _find_windows_powershell()
            proc = subprocess.run(
                [ps, "-NoProfile", "-NonInteractive", "-InputFormat", "None", "-Command",
                 "[Windows.Media.Ocr.OcrEngine,Windows.Foundation,ContentType=WindowsRuntime]::MaxImageDimension"],
                stdin=subprocess.DEVNULL, capture_output=True, timeout=10,
            )
            if proc.returncode:
                raise RuntimeError("Nu s-a putut determina dimensiunea maximă Windows OCR.")
            limit = int(proc.stdout.decode("utf-8", errors="replace").strip())
        if limit < 1:
            raise RuntimeError("Windows OCR a raportat o dimensiune maximă invalidă.")
        self._winrt_image_limit = limit
        return limit

    def _ocr_image_batch(self, images: list) -> list[list[dict]]:
        if not images:
            return []
        backend = _detect_os_native_backend()
        if backend in {"apple-vision", "ocrmac"}:
            return [self._ocr_image_apple_vision(img) for img in images]
        if backend in {"winrt-python", "winrt-powershell"}:
            from PIL import Image
            limit = self._get_winrt_max_image_dimension(backend)
            prepared = []
            for img in images:
                factor = min(1.0, limit / max(img.size))
                if factor < 1.0:
                    prepared.append(img.resize(
                        (max(1, int(img.width * factor)), max(1, int(img.height * factor))),
                        Image.Resampling.LANCZOS,
                    ))
                else:
                    prepared.append(img)
            recognize = self._ocr_images_winrt_python if backend == "winrt-python" else self._ocr_images_winrt_powershell
            try:
                result = recognize(prepared)
                if len(result) != len(images):
                    raise RuntimeError(f"Windows OCR a returnat {len(result)} pagini pentru {len(images)} imagini.")
                for original, scaled, lines in zip(images, prepared, result):
                    if scaled is original:
                        continue
                    sx, sy = original.width / scaled.width, original.height / scaled.height
                    for line in lines:
                        for item in [line] + list(line.get("words") or []):
                            box = item.get("bbox")
                            if isinstance(box, (list, tuple)) and len(box) >= 4:
                                item["bbox"] = [int(round(v * scale)) for v, scale in zip(box[:4], (sx, sy, sx, sy))]
                return result
            finally:
                for original, scaled in zip(images, prepared):
                    if scaled is not original:
                        scaled.close()
        raise RuntimeError(f"OS Native OCR nu este disponibil pe platforma {sys.platform}.")

    def _run_all_pages(self, pdf_path: str, page_map: list[int] | None = None):
        total_pages = _count_input_pages(pdf_path)
        backend = _detect_os_native_backend()
        # Pe Windows PowerShell, grupăm câte 12 pagini într-un singur proces WinRT
        # pentru a amortiza pornirea (~0.3s) și a păstra progresul fluent.
        chunk_size = 12 if backend == "winrt-powershell" else 1

        pages_out: list[PageOCR] = []
        texts_out: list[str] = []
        structured_out: list[tuple[str, float]] = []

        pending: list[tuple[int, int, object, list, list, tuple, bool, object, dict]] = []
        done = 0

        def flush_pending():
            nonlocal done
            if not pending:
                return
            active_entries = [item for item in pending if item[2] is not None]
            ocr_results = self._ocr_image_batch([item[2] for item in active_entries]) if active_entries else []
            res_iter = iter(ocr_results)
            for page_idx, orig_page, prepared_img, manual_regions, table_regions, image_size, geometry_changed, geometry, detected_regions in pending:
                if prepared_img is None:
                    pages_out.append(_map_page_to_source(PageOCR(
                        skipped_blank=True,
                        page=page_idx,
                        original_page=orig_page,
                        rotation_applied=0,
                        width_px=image_size[0],
                        height_px=image_size[1],
                        geometry_transformed=geometry_changed,
                        paragraphs=[],
                        words=[],
                        **detected_regions,
                    ), geometry=geometry))
                    done += 1
                    self._notify_progress(done, total_pages, os_native_platform_label())
                    continue

                raw_lines = next(res_iter, [])
                w_px, h_px = prepared_img.size
                manual_paras = _manual_table_paragraphs(prepared_img, manual_regions, self.tesseract_languages, page_idx)
                blocked = [tuple(p["bbox"]) for p in manual_paras]
                auto_tables, auto_bboxes = _detected_table_texts_and_bboxes(
                    prepared_img,
                    table_regions,
                    self.tesseract_languages,
                    bool(self.preprocessing_options.get("detect_tables")),
                )
                blocked = blocked + auto_bboxes

                page_text, page_struct, page_paras, page_words = _assemble_lines_to_page(
                    raw_lines,
                    width=w_px,
                    height=h_px,
                    page_idx=page_idx,
                    exclude_header_footer=self.exclude_header_footer,
                    header_ratio=self.header_ratio,
                    footer_ratio=self.footer_ratio,
                    header_first_only=self.header_first_only,
                    footer_first_only=self.footer_first_only,
                    blocked_bboxes=blocked,
                    source_page=orig_page,
                )

                combined_text, merged_struct, page_paras = _merge_page_tables(
                    page_paras, page_struct, manual_paras, auto_tables, auto_bboxes,
                    page_idx=page_idx, width=w_px, height=h_px,
                )
                structured_out.extend(merged_struct)
                if combined_text:
                    texts_out.append(combined_text)
                pages_out.append(_map_page_to_source(PageOCR(
                    page=page_idx,
                    original_page=orig_page,
                    rotation_applied=0,
                    width_px=w_px,
                    height_px=h_px,
                    geometry_transformed=geometry_changed,
                    paragraphs=page_paras,
                    words=page_words,
                    **detected_regions,
                ), geometry=geometry))
                done += 1
                self._notify_progress(done, total_pages, os_native_platform_label())
            pending.clear()

        for page_idx, raw_img in enumerate(_iter_pages_as_images(pdf_path, self.dpi), start=1):
            i = page_idx - 1
            orig_page = page_map[i] if page_map and i < len(page_map) else page_idx
            img, table_regions, _fr, _sr = self._prepare_image(raw_img)
            detected_regions = dict(table_regions=_serialize_regions(table_regions),
                                    figure_regions=_serialize_regions(_fr), stamp_regions=_serialize_regions(_sr))
            manual_regions = _manual_regions_for_image(_load_manual_preprocess_regions(pdf_path, orig_page), img)
            img = _apply_manual_non_text_regions(
                img,
                manual_regions,
                remove_stamps=bool(self.preprocessing_options.get("remove_stamps")),
            )
            if _should_skip_blank_page(img, self.skip_blank_pages):
                pending.append((page_idx, orig_page, None, manual_regions, [], img.size, bool(img.info.get("batchocr_geometry_transformed")), _page_image_geometry(img), detected_regions))
            else:
                pending.append((page_idx, orig_page, img, manual_regions, table_regions, img.size, bool(img.info.get("batchocr_geometry_transformed")), _page_image_geometry(img), detected_regions))
            if len(pending) >= chunk_size:
                flush_pending()

        flush_pending()
        return "\n\n".join(t for t in texts_out if t), structured_out, pages_out

    def process_pdf(self, pdf_path: str) -> str:
        text, _structured, _pages = self._run_all_pages(pdf_path)
        return text

    def process_pdf_structured(self, pdf_path: str) -> list[tuple[str, float]]:
        _text, structured, _pages = self._run_all_pages(pdf_path)
        return structured

    def process_pdf_paged(self, pdf_path: str, page_map: list[int] | None = None) -> PagedOCRResult:
        text, _structured, pages = self._run_all_pages(pdf_path, page_map=page_map)
        return PagedOCRResult(text=text, pages=pages)


# ---------------------------------------------------------------------------
# RapidOCR — PP-OCRv5 Latin pe ONNX Runtime (rapid pe CPU, fără PyTorch necesar)
# ---------------------------------------------------------------------------

def _rapidocr_models_dir() -> Path:
    base = Path(os.environ.get("BATCHOCR_CACHE_DIR") or _default_cache_base())
    target = base / "rapidocr"
    try:
        target.mkdir(parents=True, exist_ok=True)
    except OSError:
        pass
    return target


def _detect_rapidocr_backend() -> tuple[str | None, str | None]:
    """Returnează (package_name, inference_backend) pentru RapidOCR."""
    if importlib.util.find_spec("rapidocr") is not None:
        if importlib.util.find_spec("onnxruntime") is not None:
            return ("rapidocr", "onnxruntime")
        if importlib.util.find_spec("openvino") is not None:
            return ("rapidocr", "openvino")
        if importlib.util.find_spec("torch") is not None:
            return ("rapidocr", "torch")
        return (None, None)
    if importlib.util.find_spec("rapidocr_onnxruntime") is not None:
        return ("rapidocr_onnxruntime", "onnxruntime")
    return (None, None)


def _resolve_rapidocr_lang_rec(languages: list[str] | None) -> str:
    codes = normalize_ocr_languages(languages)
    cyrillic = {"rus", "ukr", "bul", "srp"}
    latin = {"ron", "eng", "fra", "deu", "spa", "ita", "hun", "por", "nld", "pol", "ces",
             "slk", "tur", "hrv", "lat", "dan", "swe", "nor", "fin", "est", "lav", "lit", "cat", "sqi"}
    unknown = set(codes) - latin - cyrillic - {"ell"}
    if unknown:
        raise ValueError("Limbile " + ", ".join(sorted(unknown)) + " nu sunt configurate pentru RapidOCR. Alege Tesseract pentru aceste limbi.")
    scripts = ({"cyrillic"} if set(codes) & cyrillic else set())
    scripts |= {"el"} if "ell" in codes else set()
    scripts |= {"latin"} if (set(codes) - {"eng"}) & latin else set()
    if len(scripts) > 1:
        raise ValueError("RapidOCR folosește un singur model de alfabet per document. Pentru combinații latin/chirilic/grec alege Tesseract.")
    return next(iter(scripts), "latin")


def _detect_onnx_execution_provider() -> dict:
    """Detectează cel mai rapid provider ONNX Runtime (DirectML / CoreML / CUDA / CPU).

    Setează `BATCHOCR_ONNX_CPU=1` pentru a forța rularea pe CPU.
    """
    if importlib.util.find_spec("onnxruntime") is None:
        return {"provider": "", "accelerator": "none", "available_providers": []}
    try:
        import onnxruntime as ort  # type: ignore[import-not-found]
        avail = list(ort.get_available_providers() or [])
    except Exception:
        return {"provider": "", "accelerator": "none", "available_providers": []}

    if os.environ.get("BATCHOCR_ONNX_CPU", "").strip() == "1":
        return {"provider": "CPUExecutionProvider", "accelerator": "cpu", "available_providers": avail}

    if sys.platform == "win32":
        if "DmlExecutionProvider" in avail:
            return {"provider": "DmlExecutionProvider", "accelerator": "directml", "available_providers": avail}
        if "CUDAExecutionProvider" in avail:
            return {"provider": "CUDAExecutionProvider", "accelerator": "cuda", "available_providers": avail}
    elif sys.platform == "darwin":
        if "CoreMLExecutionProvider" in avail:
            return {"provider": "CoreMLExecutionProvider", "accelerator": "coreml", "available_providers": avail}
    else:
        if "CUDAExecutionProvider" in avail:
            return {"provider": "CUDAExecutionProvider", "accelerator": "cuda", "available_providers": avail}

    provider = "CPUExecutionProvider" if "CPUExecutionProvider" in avail else (avail[0] if avail else "")
    return {"provider": provider, "accelerator": "cpu" if provider else "none", "available_providers": avail}


def rapidocr_runtime_info(languages=None) -> dict:
    pkg, backend = _detect_rapidocr_backend()
    lang_rec = _resolve_rapidocr_lang_rec(languages)
    ocr_version = "PP-OCRv5" if backend in {"onnxruntime", "openvino"} else ("PP-OCRv4" if backend == "torch" else "")
    ep_info = _detect_onnx_execution_provider() if backend == "onnxruntime" else {
        "provider": "",
        "accelerator": backend or "none",
        "available_providers": [],
    }
    return {
        "available": pkg is not None,
        "package": pkg or "",
        "backend": backend or "",
        "ocr_version": ocr_version,
        "lang_rec": lang_rec,
        "execution_provider": ep_info["provider"],
        "accelerator": ep_info["accelerator"],
        "available_providers": ep_info["available_providers"],
        "model_dir": str(_rapidocr_models_dir()),
    }


def _rapidocr_params_for_v4(languages=None) -> tuple[dict, str]:
    """Parametri RapidOCR v3+ cu cache user writable, DirectML/CoreML și PP-OCRv5 Latin pe ONNX."""
    pkg, backend = _detect_rapidocr_backend()
    lang_rec = _resolve_rapidocr_lang_rec(languages)
    model_root = str(_rapidocr_models_dir())
    if pkg != "rapidocr" or not backend:
        return {}, backend or ""

    from rapidocr import EngineType, LangDet, LangRec, ModelType, OCRVersion  # type: ignore[import-not-found]

    engine_enum = {
        "onnxruntime": EngineType.ONNXRUNTIME,
        "openvino": EngineType.OPENVINO,
        "torch": EngineType.TORCH,
    }.get(backend, EngineType.ONNXRUNTIME)

    lang_rec_enum = {
        "latin": LangRec.LATIN,
        "cyrillic": LangRec.CYRILLIC,
        "el": LangRec.EL,
        "en": LangRec.EN,
    }.get(lang_rec, LangRec.LATIN)

    # PP-OCRv5 are model dedicat `latin_PP-OCRv5_rec_mobile` pe ONNX Runtime / OpenVINO;
    # pe backend Torch, PP-OCRv4 oferă `latin_PP-OCRv3_rec_mobile`.
    ocr_ver = OCRVersion.PPOCRV5 if backend in {"onnxruntime", "openvino"} else OCRVersion.PPOCRV4

    params: dict = {
        "Global.model_root_dir": model_root,
        "Global.log_level": "error",
        "Global.use_cls": False,
        "Det.engine_type": engine_enum,
        "Det.lang_type": LangDet.CH,
        "Det.model_type": ModelType.MOBILE,
        "Det.ocr_version": ocr_ver,
        "Cls.engine_type": engine_enum,
        "Cls.model_type": ModelType.MOBILE,
        "Cls.ocr_version": ocr_ver,
        "Rec.engine_type": engine_enum,
        "Rec.lang_type": lang_rec_enum,
        "Rec.model_type": ModelType.MOBILE,
        "Rec.ocr_version": ocr_ver,
    }
    if backend == "onnxruntime":
        params["EngineConfig.onnxruntime.intra_op_num_threads"] = min(4, max(1, os.cpu_count() or 4))
        ep = _detect_onnx_execution_provider()
        if ep["accelerator"] == "directml":
            params["EngineConfig.onnxruntime.use_dml"] = True
        elif ep["accelerator"] == "coreml":
            params["EngineConfig.onnxruntime.use_coreml"] = True
        elif ep["accelerator"] == "cuda":
            params["EngineConfig.onnxruntime.use_cuda"] = True
    return params, backend


def _quad_to_xywh(box) -> list[int] | None:
    if box is None:
        return None
    try:
        pts = list(box)
        if len(pts) == 4 and isinstance(pts[0], (list, tuple)) or hasattr(pts[0], "__len__"):
            xs = [float(p[0]) for p in pts]
            ys = [float(p[1]) for p in pts]
            x1, x2 = min(xs), max(xs)
            y1, y2 = min(ys), max(ys)
            return [int(round(x1)), int(round(y1)), max(1, int(round(x2 - x1))), max(1, int(round(y2 - y1)))]
        if len(pts) >= 4:
            x1, y1, x2, y2 = [float(v) for v in pts[:4]]
            return [int(round(x1)), int(round(y1)), max(1, int(round(x2 - x1))), max(1, int(round(y2 - y1)))]
    except Exception:
        return None
    return None


class RapidOCREngine(OCREngineBase):
    """RapidOCR — PP-OCRv5 Latin pe ONNX Runtime (rapid pe CPU, modele ~20-30 MB)."""

    name = "rapidocr"

    def __init__(
        self,
        languages: str | list[str] | None = None,
        dpi: int = 300,
        use_preprocessing: bool = True,
        preprocessing_options: dict | None = None,
        skip_blank_pages: bool = False,
        exclude_header_footer: bool = False,
        header_ratio: float = DEFAULT_HEADER_RATIO,
        footer_ratio: float = DEFAULT_FOOTER_RATIO,
        header_first_only: bool = False,
        footer_first_only: bool = False,
    ):
        self.languages = normalize_ocr_languages(languages)
        self.tesseract_languages = normalize_tesseract_language_string(self.languages)
        self.preprocessing_options = TesseractEngine._normalize_preprocessing_options(preprocessing_options, default_dpi=dpi)
        self.dpi = TesseractEngine._normalize_dpi(self.preprocessing_options.get("dpi", dpi))
        self.use_preprocessing = use_preprocessing
        self.skip_blank_pages = bool(skip_blank_pages or self.preprocessing_options.get("skip_blank_pages"))
        self.exclude_header_footer = exclude_header_footer
        self.header_ratio = header_ratio
        self.footer_ratio = footer_ratio
        self.header_first_only = bool(header_first_only)
        self.footer_first_only = bool(footer_first_only)
        self._engine = None
        self._init_lock = threading.Lock()

    @property
    def available(self) -> bool:
        pkg, _backend = _detect_rapidocr_backend()
        return pkg is not None

    def _lazy_init(self):
        if self._engine is not None:
            return
        with self._init_lock:
            if self._engine is not None:
                return
            pkg, _backend = _detect_rapidocr_backend()
            if pkg == "rapidocr":
                from rapidocr import RapidOCR  # type: ignore[import-not-found]
                params, _ = _rapidocr_params_for_v4(self.languages)
                self._engine = RapidOCR(params=params)
                return
            if pkg == "rapidocr_onnxruntime":
                if set(self.languages) - {"eng"}:
                    raise RuntimeError("Pachetul vechi rapidocr_onnxruntime nu respectă selecția acestor limbi. Instalează rapidocr și onnxruntime.")
                from rapidocr_onnxruntime import RapidOCR  # type: ignore[import-not-found]
                self._engine = RapidOCR()
                return
            raise RuntimeError(
                "RapidOCR nu este instalat sau lipsește backend-ul ONNX Runtime. "
                "Instalează: pip install rapidocr onnxruntime"
            )

    def _prepare_image(self, img):
        return TesseractEngine._prepare_image(self, img)

    def _ocr_single_image(self, img) -> list[dict]:
        import numpy as np

        self._lazy_init()
        rgb = np.asarray(img.convert("RGB"))
        bgr = rgb[:, :, ::-1].copy()
        res = self._engine(bgr)

        lines: list[dict] = []
        # RapidOCR v3+: RapidOCROutput cu .boxes, .txts, .scores
        if hasattr(res, "txts") and hasattr(res, "boxes"):
            boxes = res.boxes if res.boxes is not None else []
            txts = res.txts if res.txts is not None else []
            scores = res.scores if getattr(res, "scores", None) is not None else [None] * len(txts)
            for box, txt, sc in zip(boxes, txts, scores):
                text = str(txt or "").strip()
                xywh = _quad_to_xywh(box)
                if text and xywh:
                    conf_val = round(max(0.0, min(1.0, float(sc))), 3) if sc is not None else None
                    lines.append({"text": text, "bbox": xywh, "words": [], "conf": conf_val})
            return lines

        # rapidocr_onnxruntime legacy: (list[[box, txt, score]], elapse)
        items = res[0] if isinstance(res, tuple) else res
        for entry in (items or []):
            if not isinstance(entry, (list, tuple)) or len(entry) < 2:
                continue
            xywh = _quad_to_xywh(entry[0])
            text = str(entry[1] or "").strip()
            sc = entry[2] if len(entry) >= 3 else None
            if text and xywh:
                conf_val = round(max(0.0, min(1.0, float(sc))), 3) if sc is not None else None
                lines.append({"text": text, "bbox": xywh, "words": [], "conf": conf_val})
        return lines

    def _process_page(self, pdf_path: str, page_idx: int, orig_page: int, raw_img):
        img, table_regions, _fr, _sr = self._prepare_image(raw_img)
        manual_regions = _manual_regions_for_image(_load_manual_preprocess_regions(pdf_path, orig_page), img)
        img = _apply_manual_non_text_regions(
            img,
            manual_regions,
            remove_stamps=bool(self.preprocessing_options.get("remove_stamps")),
        )
        w_px, h_px = img.size
        if _should_skip_blank_page(img, self.skip_blank_pages):
            return (
                _map_page_to_source(PageOCR(
                    skipped_blank=True,
                    page=page_idx,
                    original_page=orig_page,
                    rotation_applied=0,
                    width_px=w_px,
                    height_px=h_px,
                    geometry_transformed=bool(img.info.get("batchocr_geometry_transformed")),
                    paragraphs=[],
                    words=[],
                ), img),
                "",
                [],
            )

        raw_lines = self._ocr_single_image(img)
        manual_paras = _manual_table_paragraphs(img, manual_regions, self.tesseract_languages, page_idx)
        blocked = [tuple(p["bbox"]) for p in manual_paras]
        auto_tables, auto_bboxes = _detected_table_texts_and_bboxes(
            img,
            table_regions,
            self.tesseract_languages,
            bool(self.preprocessing_options.get("detect_tables")),
        )
        blocked = blocked + auto_bboxes

        page_text, page_struct, page_paras, page_words = _assemble_lines_to_page(
            raw_lines,
            width=w_px,
            height=h_px,
            page_idx=page_idx,
            exclude_header_footer=self.exclude_header_footer,
            header_ratio=self.header_ratio,
            footer_ratio=self.footer_ratio,
            header_first_only=self.header_first_only,
            footer_first_only=self.footer_first_only,
            blocked_bboxes=blocked,
            source_page=orig_page,
        )

        combined, structured, page_paras = _merge_page_tables(
            page_paras, page_struct, manual_paras, auto_tables, auto_bboxes,
            page_idx=page_idx, width=w_px, height=h_px,
        )
        return (
            _map_page_to_source(PageOCR(
                page=page_idx,
                original_page=orig_page,
                rotation_applied=0,
                width_px=w_px,
                height_px=h_px,
                geometry_transformed=bool(img.info.get("batchocr_geometry_transformed")),
                paragraphs=page_paras,
                words=page_words,
                table_regions=_serialize_regions(table_regions),
                figure_regions=_serialize_regions(_fr),
                stamp_regions=_serialize_regions(_sr),
            ), img),
            combined,
            structured,
        )

    def process_pdf(self, pdf_path: str) -> str:
        self._lazy_init()
        total_pages = _count_input_pages(pdf_path)
        texts: list[str] = []
        for page_idx, raw_img in enumerate(_iter_pages_as_images(pdf_path, self.dpi), start=1):
            _page, text, _struct = self._process_page(pdf_path, page_idx, page_idx, raw_img)
            if text:
                texts.append(text)
            self._notify_progress(page_idx, total_pages, "RapidOCR")
        return "\n\n".join(texts)

    def process_pdf_structured(self, pdf_path: str) -> list[tuple[str, float]]:
        self._lazy_init()
        total_pages = _count_input_pages(pdf_path)
        out: list[tuple[str, float]] = []
        for page_idx, raw_img in enumerate(_iter_pages_as_images(pdf_path, self.dpi), start=1):
            _page, _text, struct = self._process_page(pdf_path, page_idx, page_idx, raw_img)
            out.extend(struct)
            self._notify_progress(page_idx, total_pages, "RapidOCR")
        return out

    def process_pdf_paged(self, pdf_path: str, page_map: list[int] | None = None) -> PagedOCRResult:
        self._lazy_init()
        total_pages = _count_input_pages(pdf_path)
        pages: list[PageOCR] = []
        texts: list[str] = []
        for page_idx, raw_img in enumerate(_iter_pages_as_images(pdf_path, self.dpi), start=1):
            i = page_idx - 1
            orig_page = page_map[i] if page_map and i < len(page_map) else page_idx
            page_ocr, text, _struct = self._process_page(pdf_path, page_idx, orig_page, raw_img)
            pages.append(page_ocr)
            if text:
                texts.append(text)
            self._notify_progress(page_idx, total_pages, "RapidOCR")
        return PagedOCRResult(text="\n\n".join(texts), pages=pages)


def download_rapidocr_models(languages=None) -> dict:
    """Pre-descarcă modelele RapidOCR PP-OCRv5 Latin în cache-ul utilizatorului."""
    eng = RapidOCREngine(languages=languages)
    eng._lazy_init()
    return rapidocr_runtime_info(languages)


def resolve_docling_ocr_backend(preferred: str = "auto", languages=None) -> str:
    """Alege cel mai rapid și precis backend OCR disponibil pentru Docling.

    Ordine pentru `auto`:
      1. Apple Vision (`ocrmac`) pe macOS (cel mai rapid, 0 MB modele, diacritice RO complete)
      2. Pentru română (`ron`): Tesseract CLI dacă e instalat (diacritice RO complete `ă, â, î, ș, ț`;
         modelul ONNX `latin_PP-OCRv5_rec_mobile` omite `ă, ș, ț`)
      3. RapidOCR PP-OCRv5 pe ONNX Runtime / OpenVINO (alte limbi sau dacă Tesseract lipsește)
      4. Tesseract CLI (fallback universal)
    """
    choice = str(preferred or "auto").strip().lower()
    if choice not in {"auto", "os_native", "ocrmac", "vision", "rapidocr", "tesseract"}:
        raise ValueError(f"Backend OCR Docling necunoscut: {preferred}")
    if choice in {"os_native", "ocrmac", "vision"}:
        if sys.platform == "darwin" and importlib.util.find_spec("ocrmac") is not None:
            return "os_native"
        raise ValueError("Backendul Apple Vision pentru Docling necesită macOS și ocrmac. Alege Tesseract sau RapidOCR pe acest sistem.")
    if choice == "rapidocr":
        if _detect_rapidocr_backend()[0] is not None:
            return "rapidocr"
        raise ValueError("Backendul RapidOCR cerut pentru Docling nu este instalat. Instalează rapidocr și onnxruntime sau alege alt backend.")
    if choice == "tesseract":
        return "tesseract"
    if sys.platform == "darwin" and _has_module("ocrmac"):
        return "os_native"
    has_ron = bool(languages and "ron" in normalize_ocr_languages(languages))
    if has_ron and find_tesseract() is not None:
        return "tesseract"
    pkg, backend = _detect_rapidocr_backend()
    if pkg == "rapidocr" and backend in {"onnxruntime", "openvino"}:
        return "rapidocr"
    if pkg == "rapidocr_onnxruntime":
        return "rapidocr"
    return "tesseract"

def _clean_markdown_table_entities(markdown: str) -> str:
    """Keep markdown table delimiters intact while turning HTML pipe entities
    inside cells into escaped literal pipes."""
    return re.sub(r"&#(?:124|x7c);|&vert;|&VerticalLine;", r"\\|", markdown or "", flags=re.IGNORECASE)



class DoclingEngine(OCREngineBase):
    name = "docling"

    def __init__(
        self, languages: str | list[str] | None = None,
        exclude_header_footer: bool = False,
        header_ratio: float = DEFAULT_HEADER_RATIO,
        footer_ratio: float = DEFAULT_FOOTER_RATIO,
        header_first_only: bool = False,
        footer_first_only: bool = False,
        ocr_backend: str = "auto",
        use_preprocessing: bool = False,
        preprocessing_options: dict | None = None,
        dpi: int = 300,
        skip_blank_pages: bool = False,
    ):
        self.languages = normalize_ocr_languages(languages)
        self.exclude_header_footer = exclude_header_footer
        self.header_ratio = header_ratio
        self.footer_ratio = footer_ratio
        self.header_first_only = bool(header_first_only)
        self.footer_first_only = bool(footer_first_only)
        self.ocr_backend = str(ocr_backend or "auto").strip().lower()
        self.active_ocr_backend: str = ""
        self._converter = None
        self.use_preprocessing = bool(use_preprocessing)
        self.preprocessing_options = TesseractEngine._normalize_preprocessing_options(preprocessing_options, default_dpi=dpi)
        self.dpi = self.preprocessing_options["dpi"]
        self.skip_blank_pages = bool(skip_blank_pages or self.preprocessing_options.get("skip_blank_pages"))
        self._init_lock = threading.Lock()

    @property
    def available(self) -> bool:
        try:
            import docling  # noqa: F401
            return True
        except ImportError:
            return False

    def _prepare_image(self, image):
        return TesseractEngine._prepare_image(self, image)

    def _lazy_init(self):
        with self._init_lock:
            self._initialize_converter()

    def _initialize_converter(self):
        if self._converter is not None:
            return
        _quiet_docling_tesseract_logs()
        from docling.document_converter import DocumentConverter, PdfFormatOption
        from docling.datamodel.base_models import InputFormat
        from docling.datamodel.pipeline_options import (
            PdfPipelineOptions,
            TesseractCliOcrOptions,
        )

        pipeline_options = PdfPipelineOptions()
        pipeline_options.do_ocr = True

        chosen = resolve_docling_ocr_backend(self.ocr_backend, languages=self.languages)
        ocr_options = None
        if chosen == "os_native":
            try:
                from docling.datamodel.pipeline_options import OcrMacOptions
                ocr_options = OcrMacOptions(
                    lang=normalize_bcp47_languages(self.languages),
                    force_full_page_ocr=False,
                )
                self.active_ocr_backend = "os_native"
            except Exception as exc:
                _log_engine_error("Docling OcrMacOptions init", exc)
                if self.ocr_backend != "auto":
                    raise RuntimeError(f"Nu pot inițializa Apple Vision pentru Docling: {exc}") from exc
                ocr_options = None

        if ocr_options is None and chosen == "rapidocr":
            try:
                from docling.datamodel.pipeline_options import RapidOcrOptions
                params, ro_backend = _rapidocr_params_for_v4(self.languages)
                ro_kwargs: dict = {
                    "lang": [_resolve_rapidocr_lang_rec(self.languages)],
                    "force_full_page_ocr": False,
                }
                if ro_backend in {"onnxruntime", "torch", "openvino"}:
                    ro_kwargs["backend"] = ro_backend
                if params:
                    ro_kwargs["rapidocr_params"] = params
                ocr_options = RapidOcrOptions(**ro_kwargs)
                self.active_ocr_backend = "rapidocr"
            except Exception as exc:
                _log_engine_error("Docling RapidOcrOptions init", exc)
                if self.ocr_backend != "auto":
                    raise RuntimeError(f"Nu pot inițializa RapidOCR pentru Docling: {exc}") from exc
                ocr_options = None

        if ocr_options is None:
            tess_cmd = find_tesseract() or "tesseract"
            ocr_options = TesseractCliOcrOptions(
                lang=self.languages,
                force_full_page_ocr=False,
                tesseract_cmd=tess_cmd,
            )
            self.active_ocr_backend = "tesseract"

        pipeline_options.ocr_options = ocr_options

        self._converter = DocumentConverter(
            allowed_formats=[InputFormat.PDF],
            format_options={
                InputFormat.PDF: PdfFormatOption(pipeline_options=pipeline_options)
            }
        )

    def _convert(self, file_path: str):
        """Conversie Docling. Pentru imagini convertim la PDF temporar ca să
        forțăm pipeline-ul PDF (și implicit TesseractCli), nu IMAGE (RapidOCR)."""
        if not is_image_file(file_path):
            with _suppress_native_stderr():
                return self._converter.convert(file_path)

        import tempfile
        from PIL import Image as _PILImage, ImageOps as _PILImageOps

        # Pillow open + multi-frame TIFF → PDF multi-page; altfel single-page.
        # CRITIC: `exif_transpose` pe FIECARE frame — fără asta, JPEG-urile de
        # telefon / TIFF-urile cu tag Orientation (6/8) ajung culcate în PDF-ul
        # temporar, iar TesseractCli via Docling scoate OCR garbage.
        with _suppress_native_stderr():
            src = _PILImage.open(file_path)
        frames: list = []
        try:
            i = 0
            while True:
                src.seek(i)
                f = src.copy()
                f = _PILImageOps.exif_transpose(f)
                if f.mode not in ("RGB",):
                    f = f.convert("RGB")
                frames.append(f)
                i += 1
        except EOFError:
            pass
        if not frames:
            src = _PILImageOps.exif_transpose(src)
            if src.mode not in ("RGB",):
                src = src.convert("RGB")
            frames = [src]

        with tempfile.NamedTemporaryFile(suffix=".pdf", delete=False) as tf:
            tmp_pdf = tf.name
        try:
            if len(frames) == 1:
                frames[0].save(tmp_pdf, "PDF", resolution=200.0)
            else:
                frames[0].save(
                    tmp_pdf, "PDF", resolution=200.0,
                    save_all=True, append_images=frames[1:],
                )
            with _suppress_native_stderr():
                return self._converter.convert(tmp_pdf)
        finally:
            try:
                os.unlink(tmp_pdf)
            except OSError:
                pass

    def process_pdf(self, pdf_path: str) -> str:
        if _image_preparation_requested(self) or self.skip_blank_pages or _has_manual_preprocess_regions(pdf_path) or is_image_file(pdf_path):
            return self.process_pdf_paged(pdf_path).text
        self._lazy_init()
        result = self._convert(pdf_path)
        # Construim textul direct din iterate_items, NU din export_to_markdown(),
        # ca să putem păstra markerele lettered („a)", „(i)", „1.1.") din
        # item.marker. iterate_items() include și tabelele în ordinea naturală
        # — fără asta tabelele lipsesc complet din output.
        doc_struct = result.document
        try:
            from docling_core.types.doc import TableItem
        except ImportError:
            TableItem = None  # type: ignore[assignment]

        paras: list[str] = []
        for item, _level in doc_struct.iterate_items():
            if self.exclude_header_footer and self._item_excluded_by_hf(item, doc_struct):
                continue
            # Tabel → exportat ca markdown (lizibil în .txt și .docx)
            if TableItem is not None and isinstance(item, TableItem):
                try:
                    md = item.export_to_markdown(doc=doc_struct)
                except TypeError:
                    md = item.export_to_markdown()
                md = _clean_markdown_table_entities(md).strip()
                if md:
                    paras.append(md)
                continue

            # Item text obișnuit
            if not hasattr(item, "text"):
                continue
            lbl = (getattr(item, "label", "") or "")
            t = (item.text or "").strip()
            if not t:
                continue
            # List item cu marker non-trivial → prefixează cu marker DOAR dacă
            # item.text nu conține deja markerul (Docling uneori îl include, alteori nu).
            if lbl in ("list_item", "checkbox_unselected", "checkbox_selected"):
                marker = (getattr(item, "marker", "") or "").strip()
                if marker and marker not in ("-", "•", "*", "o", "●", "◦"):
                    if not t.startswith(marker):
                        t = f"{marker} {t}"
            paras.append(t)
        return _normalize_inline_bullets("\n\n".join(paras))

    def _item_excluded_by_hf(self, item, doc_struct, page_map=None) -> bool:
        prov = getattr(item, "prov", None) or []
        page_no = int(getattr(prov[0], "page_no", 1) or 1) if prov else 1
        source_page = page_map[page_no - 1] if page_map and 0 < page_no <= len(page_map) else page_no
        raw_label = getattr(item, "label", "") or ""
        label = str(getattr(raw_label, "value", raw_label)).lower().replace("_", "-").replace(" ", "")
        first = source_page == 1
        if label in {"page-header", "pageheader", "header"}:
            return self.header_ratio > 0 and (not self.header_first_only or first)
        if label in {"page-footer", "pagefooter", "footer", "footnote"}:
            return self.footer_ratio > 0 and (not self.footer_first_only or first)
        return self._item_in_hf_zone(item, doc_struct, page_map)

    def _item_in_hf_zone(self, item, doc_struct, page_map=None) -> bool:
        """True dacă item-ul Docling e geometric în zona header sau footer.
        Folosește item.prov[0].bbox + page height din doc.pages."""
        prov = getattr(item, "prov", None)
        if not prov:
            return False
        first = prov[0]
        bbox = getattr(first, "bbox", None)
        page_no = getattr(first, "page_no", None)
        if bbox is None or page_no is None:
            return False
        pages = getattr(doc_struct, "pages", {}) or {}
        page = pages.get(page_no) if hasattr(pages, "get") else None
        if page is None:
            return False
        page_size = getattr(page, "size", None)
        if page_size is None:
            return False
        page_height = getattr(page_size, "height", 0)
        if not page_height:
            return False
        # Docling bbox: (l, t, r, b) în coordonate PDF (origin top-left sau
        # bottom-left — verificăm coord_origin).
        origin = getattr(bbox, "coord_origin", None)
        y_top = getattr(bbox, "t", None)
        y_bottom = getattr(bbox, "b", None)
        if y_top is None or y_bottom is None:
            return False
        # Dacă origin e BOTTOMLEFT, inversează: y_from_top = page_height - y
        if origin is not None and str(origin).upper().endswith("BOTTOMLEFT"):
            y_top_norm = page_height - y_top
            y_bottom_norm = page_height - y_bottom
            y_top_norm, y_bottom_norm = min(y_top_norm, y_bottom_norm), max(y_top_norm, y_bottom_norm)
        else:
            y_top_norm, y_bottom_norm = y_top, y_bottom
        source_page = page_map[page_no - 1] if page_map and 0 < page_no <= len(page_map) else page_no
        return _in_header_footer_zone(
            y_top_norm, y_bottom_norm, page_height,
            self.header_ratio, self.footer_ratio,
            source_page, self.header_first_only, self.footer_first_only,
        )

    def process_pdf_structured(self, pdf_path: str) -> list[tuple[str, float]]:
        """Docling are deja structură; convertim la (text, înălțime_pseudo).
        list_item → sentinel -1.0 (docx_writer forțează List Bullet).
        Tabelele → markdown ca paragraf BODY (până avem render real de Table)."""
        if _image_preparation_requested(self) or self.skip_blank_pages or _has_manual_preprocess_regions(pdf_path) or is_image_file(pdf_path):
            paged = self.process_pdf_paged(pdf_path)
            return [(str(p.get("text") or ""), float((p.get("bbox") or [0, 0, 0, 0])[3]))
                    for page in paged.pages for p in page.paragraphs if p.get("text")]
        self._lazy_init()
        result = self._convert(pdf_path)
        doc = result.document
        paragraphs: list[tuple[str, float]] = []

        HEADING_HEIGHTS = {1: 20.0, 2: 16.0, 3: 14.0, 4: 12.0}
        BODY_HEIGHT = 10.0
        LIST_HEIGHT = -1.0

        try:
            from docling_core.types.doc import TableItem
        except ImportError:
            TableItem = None  # type: ignore[assignment]

        for item, _level in doc.iterate_items():
            if self.exclude_header_footer and self._item_excluded_by_hf(item, doc):
                continue
            # Tabel → markdown ca paragraf BODY
            if TableItem is not None and isinstance(item, TableItem):
                try:
                    md = item.export_to_markdown(doc=doc)
                except TypeError:
                    md = item.export_to_markdown()
                md = _clean_markdown_table_entities(md).strip()
                if md:
                    paragraphs.append((md, BODY_HEIGHT))
                continue

            if not hasattr(item, "text"):
                continue
            text = (item.text or "").strip()
            if not text:
                continue
            # Skip artefactele bullet standalone (OCR citește „•" ca „e")
            if text in ("e", "E", "•"):
                continue
            label = getattr(item, "label", "") or ""
            # Exclusion header/footer opțional — label + geometric
            level = getattr(item, "level", None)

            if label in ("title",) or (label == "section_header" and (level or 99) == 1):
                h = HEADING_HEIGHTS[1]
            elif label == "section_header":
                h = HEADING_HEIGHTS.get(level or 2, HEADING_HEIGHTS[2])
            elif label in ("list_item", "checkbox_unselected", "checkbox_selected"):
                # Docling scoate marker-ul („a)", „b)", „(i)", „1.") din item.text
                # și îl pune în item.marker. Pentru a păstra numerotarea
                # contractuală, îl re-prependăm DOAR dacă textul nu-l conține
                # deja (Docling e inconsistent). În acest caz tratăm item-ul
                # ca BODY normal (nu List Bullet) — Word NU trebuie să suprapună
                # și el un • în față de „a)".
                marker = (getattr(item, "marker", "") or "").strip()
                if marker and marker not in ("-", "•", "*", "o", "●", "◦"):
                    if not text.startswith(marker):
                        text = f"{marker} {text}"
                    h = BODY_HEIGHT
                else:
                    h = LIST_HEIGHT
            else:
                h = BODY_HEIGHT
            paragraphs.append((text, h))
        return paragraphs

    def process_pdf_paged(self, pdf_path: str, page_map: list[int] | None = None) -> "PagedOCRResult":
        """Per-page OCR with paragraph-level bboxes (for preview sidecar).

        Docling exposes bboxes via `item.prov[0].bbox` in PDF coordinate points
        (72dpi). We convert to pixels at a fixed sidecar DPI of 300 so the
        preview UI has a consistent coordinate system.

        `words` is always empty — Docling's default TesseractCli pipeline does
        not surface per-word bboxes; the UI falls back to paragraph highlight.
        """
        page_geometry = {}
        manual_paragraphs = {}
        with _manual_preprocessed_pdf(
            pdf_path, self.dpi, page_map=page_map,
            prepare_image=self._prepare_image if _image_preparation_requested(self) else None,
            page_geometry=page_geometry, manual_paragraphs=manual_paragraphs,
            table_languages=normalize_tesseract_language_string(self.languages),
            remove_stamps=bool(self.preprocessing_options.get("remove_stamps")),
            skip_blank_pages=self.skip_blank_pages,
        ) as convert_path:
            if convert_path is not None:
                self._lazy_init()
                result = self._convert(convert_path)
            else:
                pages = []
                for pno, meta in page_geometry.items():
                    original = page_map[pno - 1] if page_map and pno <= len(page_map) else pno
                    page = PageOCR(pno, original, 0, *meta["size"], geometry_transformed=meta["transformed"], skipped_blank=True)
                    pages.append(_map_page_to_source(page, geometry=meta["geometry"]))
                return PagedOCRResult("", pages)
        doc_struct = result.document
        conversion_to_working = {meta["conversion_page"]: pno for pno, meta in page_geometry.items()
                                 if meta.get("conversion_page")}
        conversion_source_pages = [
            page_map[conversion_to_working[pno] - 1] if page_map else conversion_to_working[pno]
            for pno in sorted(conversion_to_working)
        ] if conversion_to_working else page_map

        DPI = self.dpi
        scale = DPI / 72.0
        raw_pages_meta = getattr(doc_struct, "pages", {}) or {}
        pages_meta = {conversion_to_working.get(pno, pno): meta for pno, meta in raw_pages_meta.items()}
        manual_table_bboxes_by_page: dict[int, list[tuple[int, int, int, int]]] = {}

        # Group by page_no during the first pass.
        paras_by_page: dict[int, list[dict]] = {}
        texts_by_page: dict[int, list[str]] = {}

        for pno, manual_paras in manual_paragraphs.items():
            if manual_paras:
                paras_by_page.setdefault(pno, []).extend(manual_paras)
                texts_by_page.setdefault(pno, []).extend(p["text"] for p in manual_paras)
            manual_table_bboxes_by_page[pno] = [tuple(p["bbox"]) for p in manual_paras]

        try:
            from docling_core.types.doc import TableItem
        except ImportError:
            TableItem = None  # type: ignore[assignment]

        for item, _level in doc_struct.iterate_items():
            if self.exclude_header_footer and self._item_excluded_by_hf(item, doc_struct, conversion_source_pages):
                continue
            # Pentru tabele: extragem ca markdown și folosim bbox-ul tabelului
            # întreg. Fără asta, tabelele lipsesc complet din preview.
            if TableItem is not None and isinstance(item, TableItem):
                try:
                    md = item.export_to_markdown(doc=doc_struct)
                except TypeError:
                    md = item.export_to_markdown()
                txt = _clean_markdown_table_entities(md).strip()
                if not txt:
                    continue
                label = "table"
            else:
                if not hasattr(item, "text"):
                    continue
                label = (getattr(item, "label", "") or "")
                txt = (item.text or "").strip()
                if not txt:
                    continue
                # Preserve list-item markers consistent with process_pdf (a), (i), 1.
                if label in ("list_item", "checkbox_unselected", "checkbox_selected"):
                    marker = (getattr(item, "marker", "") or "").strip()
                    if marker and marker not in ("-", "•", "*", "o", "●", "◦"):
                        if not txt.startswith(marker):
                            txt = f"{marker} {txt}"

            prov = getattr(item, "prov", None) or []
            if not prov:
                continue
            first = prov[0]
            conversion_page = int(getattr(first, "page_no", 1) or 1)
            pno = conversion_to_working.get(conversion_page, conversion_page)
            if page_geometry.get(pno, {}).get("blank"):
                continue
            bbox = getattr(first, "bbox", None)
            if bbox is None:
                continue

            # Docling coords: points, origin BOTTOMLEFT or TOPLEFT.
            left = float(getattr(bbox, "l", 0.0))
            top = float(getattr(bbox, "t", 0.0))
            right = float(getattr(bbox, "r", 0.0))
            bottom = float(getattr(bbox, "b", 0.0))
            origin = getattr(bbox, "coord_origin", None)

            # Per-page height in pt, for BOTTOMLEFT → TOPLEFT conversion.
            pmeta = pages_meta.get(pno) if hasattr(pages_meta, "get") else None
            psize = getattr(pmeta, "size", None) if pmeta else None
            ph_pt = float(getattr(psize, "height", 792.0)) if psize else 792.0

            if origin is not None and str(origin).upper().endswith("BOTTOMLEFT"):
                y0_pt = ph_pt - max(top, bottom)
                y1_pt = ph_pt - min(top, bottom)
            else:
                y0_pt, y1_pt = min(top, bottom), max(top, bottom)
            x0_pt, x1_pt = min(left, right), max(left, right)

            # To pixels at DPI.
            x0_px = int(round(x0_pt * scale))
            y0_px = int(round(y0_pt * scale))
            w_px = int(round((x1_pt - x0_pt) * scale))
            h_px = int(round((y1_pt - y0_pt) * scale))
            if w_px <= 0 or h_px <= 0:
                continue
            if manual_table_bboxes_by_page.get(pno) and _bbox_overlap_ratio(
                (x0_px, y0_px, w_px, h_px),
                manual_table_bboxes_by_page[pno],
            ) > 0.5:
                continue

            page_paras = paras_by_page.setdefault(pno, [])
            para_id = f"p{pno}_p{len(page_paras)}"
            page_paras.append({
                "id": para_id,
                "bbox": [x0_px, y0_px, w_px, h_px],
                "text": txt,
                "kind": "table" if label == "table" else "paragraph",
            })
            texts_by_page.setdefault(pno, []).append(txt)

        # Build PageOCR objects in sorted page order. Include pages even if they
        # only appear in pages_meta (no text) so indexing stays aligned with
        # working-pdf page count when possible.
        all_pnos = sorted(set(paras_by_page) | set(page_geometry) | set(pages_meta.keys() if hasattr(pages_meta, "keys") else []))
        pages: list[PageOCR] = []
        for pno in all_pnos:
            pmeta = pages_meta.get(pno) if hasattr(pages_meta, "get") else None
            psize = getattr(pmeta, "size", None) if pmeta else None
            pw_pt = float(getattr(psize, "width", 612.0)) if psize else 612.0
            ph_pt = float(getattr(psize, "height", 792.0)) if psize else 792.0
            orig_page = page_map[pno - 1] if page_map and 0 <= pno - 1 < len(page_map) else pno
            geometry_meta = page_geometry.get(pno)
            raster_size = (fitz.Rect(0, 0, pw_pt, ph_pt) * fitz.Matrix(scale, scale)).irect
            page_width, page_height = geometry_meta["size"] if geometry_meta else (raster_size.width, raster_size.height)
            page = PageOCR(
                page=pno,
                original_page=orig_page,
                rotation_applied=0,
                width_px=page_width,
                height_px=page_height,
                paragraphs=order_layout_items(paras_by_page.get(pno, []), page_width, page_height),
                words=[],
            )
            if geometry_meta:
                page.geometry_transformed = geometry_meta["transformed"]
                page.skipped_blank = bool(geometry_meta.get("blank"))
                for attr in ("table_regions", "figure_regions", "stamp_regions"):
                    setattr(page, attr, geometry_meta[attr])
                page = _map_page_to_source(page, geometry=geometry_meta["geometry"])
            else:
                page.geometry_mapped = True
            pages.append(page)

        text = "\n\n".join("\n".join(p["text"] for p in page.paragraphs) for page in pages)
        text = _normalize_inline_bullets(text) if text else text
        return PagedOCRResult(text=text, pages=pages)

    def convert_to_docx(self, pdf_path: str, dest: Path) -> bool:
        """Shortcut: Docling poate exporta direct docx."""
        self._lazy_init()
        try:
            result = self._converter.convert(pdf_path)
            if hasattr(result.document, "save_as_docx"):
                result.document.save_as_docx(dest)
            else:
                import docx_writer
                md = _clean_markdown_table_entities(result.document.export_to_markdown())
                docx_writer.write_with_lists(md, dest)
            ok = dest.exists() and dest.stat().st_size > 0
            # Aplică fix-ul nuclear ca să forțeze TNR + negru chiar și pe
            # output-ul direct al Docling.save_as_docx()
            if ok:
                import docx_writer
                docx_writer._nuclear_xml_fix(Path(dest))
            return ok
        except Exception as e:
            print(f"[DoclingEngine] convert_to_docx failed: {e}")
            return False




# ---------------------------------------------------------------------------
# Factory (BatchOCR v4 — 4 motoare rapide)
# ---------------------------------------------------------------------------

_REGISTRY: dict[str, type[OCREngineBase]] = {
    "os_native": OSNativeEngine,
    "tesseract": TesseractEngine,
    "rapidocr": RapidOCREngine,
    "docling": DoclingEngine,
}


def list_engines() -> dict[str, bool]:
    result: dict[str, bool] = {}
    for name in ENGINE_ORDER:
        cls = _REGISTRY[name]
        try:
            result[name] = bool(cls().available)
        except Exception as exc:
            _log_engine_error(f"engine availability check: {name}", exc)
            result[name] = False
    return result


def list_engines_fast() -> dict[str, bool]:
    """Verificare rapidă la pornire fără a încărca biblioteci ML grele."""
    checks = {
        "os_native": lambda: _detect_os_native_backend() is not None,
        "tesseract": lambda: find_tesseract() is not None,
        "rapidocr": lambda: _detect_rapidocr_backend()[0] is not None,
        "docling": lambda: importlib.util.find_spec("docling") is not None,
    }
    return {name: bool(checks[name]()) for name in ENGINE_ORDER}


def get_engine(name: str, **kwargs) -> OCREngineBase:
    key = require_engine_allowed(name)
    cls = _REGISTRY[key]
    try:
        params = inspect.signature(cls).parameters
        filtered = {k: v for k, v in kwargs.items() if k in params}
    except (TypeError, ValueError):
        filtered = kwargs
    return cls(**filtered)
