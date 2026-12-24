"""
Batch Processor — descoperă PDF-uri recursiv din MULTIPLE foldere și le procesează concurent.
Echivalent: BatchProcessor.swift

Comunicare cu UI-ul prin queue.Queue (thread-safe).
"""

import json
import os
import re
import shutil
import sys
import tempfile
import threading
import traceback
import unicodedata
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass
from datetime import datetime
from difflib import SequenceMatcher
from enum import Enum, auto
from pathlib import Path
from queue import Queue

from . import docx_writer, html_writer, md_json_writer, searchable_pdf
from .romanian_diacritics import restore_romanian_diacritics
from .anonymizer import (
    anonymize_paged_result,
    anonymize_text,
    manual_redaction_labels,
    normalize_options as normalize_anonymize_options,
)

def _apply_manual_labels(text: str, labels: dict[str, str]) -> str:
    """Replace each manual label key with its replacement value in text."""
    if not labels:
        return text
    out = str(text or "")
    for find, replace in labels.items():
        # Simple string replacement (case-insensitive for Romanian names)
        if find and replace:
            out = re.sub(re.escape(find), lambda _match: replace, out, flags=re.IGNORECASE)
    return out


def _manual_anon_labels(manual_boxes: dict[str, list[dict]]) -> dict[str, str]:
    """Return {text_to_replace: replacement_label} from validated boxes."""
    labels: dict[str, str] = {}
    for boxes in manual_boxes.values():
        for box in boxes:
            label = str(box.get("label", "")).strip()
            if label:
                labels[label] = "[NUME]"
    return labels


def _load_manual_anon_boxes(source_path: str) -> dict[str, list[dict]]:
    """Load validated per-page manual redaction boxes from the sidecar."""
    sp = Path(str(source_path))
    p = sp.with_suffix(sp.suffix + ".anonboxes.json")
    if not p.is_file():
        return {}
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise RuntimeError(f"Nu pot citi zonele manuale de anonimizare din {p}: {exc}") from exc
    if not isinstance(data, dict) or not isinstance(data.get("anon_boxes", {}), dict):
        raise RuntimeError(f"Sidecar-ul de anonimizare {p} are structură invalidă")
    raw_pages = data.get("anon_boxes", {})
    result: dict[str, list[dict]] = {}
    for page, boxes in raw_pages.items():
        if not isinstance(boxes, list):
            raise RuntimeError(f"Pagina {page} din {p} nu conține o listă de zone")
        result[str(page)] = [box for box in boxes if isinstance(box, dict)]
    return result


def _has_manual_preprocess_regions(source_path: str) -> bool:
    try:
        sp = Path(str(source_path))
        p = sp.with_suffix(sp.suffix + ".prepregions.json")
        if not p.is_file():
            return False
        data = json.loads(p.read_text(encoding="utf-8"))
        return any(data.get("regions", {}).values())
    except Exception:
        return False


def _copy_manual_preprocess_regions(source_path: str, working_pdf: str, rotations: dict[int, int] | None = None) -> None:
    """Copy manual preprocessing sidecar next to a temporary working PDF."""
    src_path = Path(str(source_path))
    src = src_path.with_suffix(src_path.suffix + ".prepregions.json")
    dst_path = Path(str(working_pdf))
    dst = dst_path.with_suffix(dst_path.suffix + ".prepregions.json")
    if src.is_file() and src.resolve() != dst.resolve():
        if not rotations:
            shutil.copyfile(src, dst)
            return
        from .geometry import matrix_for_rotation, transform_normalized_region
        data = json.loads(src.read_text(encoding="utf-8"))
        for page_key, regions in (data.get("regions") or {}).items():
            rotation = int(rotations.get(int(page_key), 0)) % 360
            if rotation:
                # Percent rectangles rotate identically on a unit square;
                # the aspect ratio is accounted for by normalization.
                matrix = matrix_for_rotation(100, 100, rotation)
                data["regions"][page_key] = [
                    transform_normalized_region(region, matrix, (100, 100), (100, 100))
                    for region in regions
                ]
        dst.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
from .ocr_engines import (
    IMAGE_EXTENSIONS,
    OCREngineBase,
    PDF_EXTENSIONS,
    PageOCR,
    PagedOCRResult,
    SUPPORTED_INPUT_EXTS,
    canonical_engine_id,
    get_engine,
    normalize_tesseract_language_string,
    ocr_cpu_budget,
)
from .layout_templates import get_layout_template
from .reading_order import order_layout_items
from .runtime_paths import logs_dir as _runtime_logs_dir
from .spell_corrector import SpellCorrector, normalize_romanian_ocr_glyphs

SUPPORTED_FORMATS = ("txt", "docx", "pdf", "html", "md", "json")
INPUT_KINDS = ("pdf", "image")


def _merge_text_lines_to_paragraphs(text: str) -> str:
    """Multi-cue paragraph detection for OCR text.

    Cues adapted from ABBYY/LEADTOOLS/LABLER methods:
      (1) blank-line gap ratio   (2) short-line ending   (3) indentation
      (4) ALL-CAPS heading       (5) punctuation ending   (6) colon heading
    Merges body lines that belong together, keeps headings separate.
    """
    lines = str(text or "").split("\n")
    non_empty = [l.strip() for l in lines if l.strip()]
    if len(non_empty) <= 1:
        return "\n".join(non_empty)

    lengths = sorted(len(s) for s in non_empty)
    median_len = lengths[len(lengths) // 2] if lengths else 40

    # Thresholds (tuned for Romanian legal documents)
    t_short = 0.45       # below this fraction of median → short line
    t_gap = 1.5          # blank lines to break paragraph
    t_indent = 3          # leading spaces to detect indentation

    out: list[str] = []
    buf: list[str] = []
    table_buf: list[str] = []
    empty_count = 0
    last_len = 0

    def flush() -> None:
        if buf:
            out.append(" ".join(buf))
            buf.clear()

    def flush_table() -> None:
        nonlocal table_buf
        if table_buf:
            out.append("\n".join(table_buf))
            table_buf = []

    def is_heading(s: str) -> bool:
        if not s:
            return False
        if s == s.upper() and 3 <= len(s) <= 100:
            return True
        if len(s) <= 70 and s.rstrip().endswith(":"):
            return True
        if re.match(r"^(?:Art\.?|Articolul|Capitolul|Secțiunea|Secţiunea|Anexa|CAP\.?)\s+\d", s):
            return True
        return False

    for line in lines:
        stripped = line.strip()

        if stripped.startswith(("[HEADER REPETITIV]", "[FOOTER REPETITIV]")):
            if buf:
                flush()
            flush_table()
            out.append(stripped)
            empty_count = 1
            last_len = len(stripped)
            continue

        # Detectează linii de tabel markdown — le păstrăm ca bloc intact
        if stripped.startswith("|") and stripped.endswith("|"):
            if buf:
                flush()
            table_buf.append(stripped)
            empty_count = 0
            continue
        elif table_buf:
            flush_table()

        # Figuri — marcate cu [FIGURĂ: ...] — le păstrăm separate
        if stripped.startswith("[FIGURĂ:") and stripped.endswith("px]"):
            if buf:
                flush()
            out.append(stripped)
            empty_count = 0
            continue

        if not stripped:
            empty_count += 1
            continue

        indent = len(line) - len(line.lstrip())
        line_len = len(stripped)
        is_short = line_len < median_len * t_short and line_len > 0
        ends_para = bool(re.search(r"[.!?»\"')\]]$", stripped))
        is_indented = indent >= t_indent and last_len > 0
        heading = is_heading(stripped)

        break_here = bool(
            heading
            or (empty_count >= t_gap)
            or (is_indented and buf)
            or (is_short and ends_para and buf)
        )

        if break_here and buf:
            flush()
            if empty_count >= t_gap:
                out.append("")

        buf.append(stripped)
        empty_count = 0
        last_len = line_len

    flush_table()
    flush()
    return "\n\n".join(out)


_LETTER_CHARS = "A-Za-zĂÂÎȘȚăâîșț"
_LINE_END_HYPHEN_RE = re.compile(
    rf"(?P<left>[{_LETTER_CHARS}]{{2,}})-[ \t]*\r?\n[ \t]*(?P<right>[{_LETTER_CHARS}]{{2,}})"
)
_KEEP_LINE_END_HYPHEN_LEFT = {
    "decret",
    "nord",
    "sud",
    "est",
    "vest",
}
_KEEP_LINE_END_HYPHEN_LEFT_SUFFIXES = ("ico",)


def _should_keep_line_end_hyphen(left: str, right: str) -> bool:
    if left[:1].isupper() and left[1:].islower() and right[:1].isupper() and right[1:].islower():
        return True
    left_norm = str(left or "").casefold()
    if left_norm in _KEEP_LINE_END_HYPHEN_LEFT:
        return True
    return left_norm.endswith(_KEEP_LINE_END_HYPHEN_LEFT_SUFFIXES)


def _join_line_end_hyphenation(text: str) -> str:
    """Remove OCR line-end hyphenation without touching normal compounds."""
    value = str(text or "")

    def repl(match: re.Match) -> str:
        left = match.group("left")
        right = match.group("right")
        # Keep likely real compounds split across lines, e.g. Cluj-\nNapoca or decret-\nlege.
        if _should_keep_line_end_hyphen(left, right):
            return f"{left}-{right}"
        return f"{left}{right}"

    previous = None
    while previous != value:
        previous = value
        value = _LINE_END_HYPHEN_RE.sub(repl, value)
    return value


def _merge_ocr_text_for_output(text: str, join_hyphenated_line_breaks: bool = True) -> str:
    value = str(text or "")
    if join_hyphenated_line_breaks:
        value = _join_line_end_hyphenation(value)
    return _merge_text_lines_to_paragraphs(value)


def _region_percent_bbox(region: dict, width: int, height: int) -> tuple[float, float, float, float]:
    x = max(0.0, min(100.0, float(region.get("x", 0) or 0))) * width / 100.0
    y = max(0.0, min(100.0, float(region.get("y", 0) or 0))) * height / 100.0
    w = max(0.0, min(100.0, float(region.get("w", 0) or 0))) * width / 100.0
    h = max(0.0, min(100.0, float(region.get("h", 0) or 0))) * height / 100.0
    return x, y, w, h


def _load_manual_column_regions(source_path: str) -> dict[int, list[dict]]:
    try:
        src = Path(str(source_path))
        sidecar = src.with_suffix(src.suffix + ".prepregions.json")
        if not sidecar.is_file():
            return {}
        data = json.loads(sidecar.read_text(encoding="utf-8"))
        out: dict[int, list[dict]] = {}
        for page_key, regions in (data.get("regions") or {}).items():
            page_regions = [
                r for r in (regions or [])
                if isinstance(r, dict)
                and str(r.get("source", "")).lower() != "detected"
                and str(r.get("type", "")).lower() == "column"
            ]
            if page_regions:
                try:
                    out[int(page_key)] = page_regions
                except (TypeError, ValueError):
                    continue
        return out
    except Exception:
        return {}


def _apply_column_reading_order(
    paged: PagedOCRResult | None,
    column_regions_by_page: dict[int, list[dict]] | None,
) -> PagedOCRResult | None:
    """Sort page paragraphs by confirmed text-column bands.

    A page can contain multiple independent two-column bands separated by a
    table or a full-width section. Treating all column boxes as one global
    left/right pair makes the reader jump from the upper-left column directly
    to the lower-left column, skipping the upper-right column. Group columns
    vertically first, then read each band left-to-right.
    """
    if paged is None or not column_regions_by_page:
        return paged
    page_texts: list[str] = []
    for page in paged.pages or []:
        raw_columns = column_regions_by_page.get(int(page.original_page)) or []
        rotation = int(getattr(page, "rotation_applied", 0) or 0) % 360
        if rotation:
            from .geometry import matrix_for_rotation, transform_normalized_region
            raw_columns = [
                transform_normalized_region(region, matrix_for_rotation(100, 100, rotation), (100, 100), (100, 100))
                for region in raw_columns
            ]
        source_size = (int(page.width_px or 1), int(page.height_px or 1))
        page_w = int(getattr(page, "layout_width_px", 0) or page.width_px or 1)
        page_h = int(getattr(page, "layout_height_px", 0) or page.height_px or 1)
        if getattr(page, "source_to_layout", None):
            from .geometry import transform_normalized_region
            raw_columns = [transform_normalized_region(region, page.source_to_layout, source_size, (page_w, page_h))
                           for region in raw_columns]
        columns = [
            _region_percent_bbox(region, page_w, page_h)
            for region in raw_columns
            if str(region.get("type", "")).lower() == "column"
        ]
        columns = [
            (x, y, max(1.0, w), max(1.0, h))
            for x, y, w, h in columns
            if w > page_w * 0.05 and h > page_h * 0.10
        ]
        columns.sort(key=lambda box: (box[1], box[0]))
        if len(columns) < 2:
            page_text = "\n\n".join(
                str(p.get("text", "")).strip()
                for p in (page.paragraphs or [])
                if str(p.get("text", "")).strip()
            )
            if page_text:
                page_texts.append(page_text)
            continue

        bands: list[list[tuple[float, float, float, float]]] = []
        for column in columns:
            _x, y, _w, h = column
            bottom = y + h
            placed = False
            for band in bands:
                band_y0 = min(item[1] for item in band)
                band_y1 = max(item[1] + item[3] for item in band)
                overlap = min(bottom, band_y1) - max(y, band_y0)
                gap = max(y - band_y1, band_y0 - bottom, 0.0)
                if overlap > min(h, band_y1 - band_y0) * 0.25 or gap <= page_h * 0.035:
                    band.append(column)
                    placed = True
                    break
            if not placed:
                bands.append([column])
        bands = [
            sorted(band, key=lambda box: box[0])
            for band in bands
            if len(band) >= 2
        ]
        bands.sort(key=lambda band: (min(box[1] for box in band), min(box[0] for box in band)))
        if not bands:
            continue

        def paragraph_key(item: dict) -> tuple[float, float, float, float]:
            bbox = list(item.get("layout_bbox") or item.get("bbox") or [])
            x, y, w, h = [float(v or 0) for v in (bbox + [0, 0, 0, 0])[:4]]
            cx = x + w / 2.0
            cy = y + h / 2.0
            for band_idx, band in enumerate(bands):
                band_y0 = min(col_y for _col_x, col_y, _col_w, _col_h in band)
                band_y1 = max(col_y + col_h for _col_x, col_y, _col_w, col_h in band)
                if cy < band_y0:
                    return (float(band_idx) * 3.0, y, x, 0.0)
                if band_y0 <= cy <= band_y1:
                    # Full-width headings/tables inside a band are separators,
                    # not column content.
                    if w >= page_w * 0.62:
                        return (float(band_idx) * 3.0 + 1.0, y, x, 0.0)
                    for idx, (col_x, col_y, col_w, col_h) in enumerate(band):
                        if col_x <= cx <= col_x + col_w and col_y <= cy <= col_y + col_h:
                            return (float(band_idx) * 3.0 + 1.5, float(idx), y, x)
                    return (float(band_idx) * 3.0 + 2.0, y, x, 0.0)
            return (float(len(bands)) * 3.0, y, x, 0.0)

        page.paragraphs = sorted(list(page.paragraphs or []), key=paragraph_key)
        page_text = "\n\n".join(
            str(p.get("text", "")).strip()
            for p in (page.paragraphs or [])
            if str(p.get("text", "")).strip()
        )
        if page_text:
            page_texts.append(page_text)
    paged.text = "\n\n".join(page_texts)
    return paged


def _merge_ocr_line_fragments(
    left: str,
    right: str,
    join_hyphenated_line_breaks: bool = True,
) -> str:
    left = str(left or "").rstrip()
    right = str(right or "").lstrip()
    if not left:
        return right
    if not right:
        return left
    if join_hyphenated_line_breaks:
        merged = _join_line_end_hyphenation(f"{left}\n{right}")
        if "\n" not in merged:
            return merged
    return f"{left} {right}"


def _apply_line_end_hyphenation_option(
    text: str,
    paragraphs: list[tuple[str, dict]] | None,
    enabled: bool = True,
) -> tuple[str, list[tuple[str, dict]] | None]:
    if paragraphs is not None:
        if enabled:
            paragraphs = [(_join_line_end_hyphenation(t), h) for t, h in paragraphs]
        return "\n\n".join(t for t, _ in paragraphs if str(t).strip()), paragraphs
    if enabled:
        return _join_line_end_hyphenation(text), None
    return str(text or ""), None


_ROMANIAN_LETTER = "A-Za-zĂÂÎȘȚăâîșț"
_INLINE_LEGAL_BLOCK_RE = re.compile(
    rf"(?<=[.!?])\s*(?=(?:Art\.|Articolul)\s+\d)"
)
_SIGNATURE_DATE_RE = re.compile(
    rf"\b(?P<signature>[A-ZĂÂÎȘȚ]{{2,}}(?:\s+[A-ZĂÂÎȘȚ]{{2,}}){{1,4}})"
    rf"\s+(?P<date>București,\s+\d{{1,2}}\s+[a-zăâîșț]+\s+\d{{4}}\.)"
)


def _clean_ocr_layout_artifacts(text: str) -> str:
    """Repair conservative OCR/layout artifacts after line ordering.

    This does not rewrite legal content; it restores separators that OCR often
    loses when a scanned line or column boundary is flattened into plain text.
    """
    value = normalize_romanian_ocr_glyphs(str(text or ""))
    value = value.replace("\u00a0", " ")
    value = re.sub(rf"(?<=[,;:])(?=[{_ROMANIAN_LETTER}])", " ", value)
    value = _INLINE_LEGAL_BLOCK_RE.sub("\n\n", value)
    value = _SIGNATURE_DATE_RE.sub(
        lambda m: f"{m.group('signature')}\n\n{m.group('date')}",
        value,
    )
    value = re.sub(r"[ \t]{2,}", " ", value)
    value = re.sub(r"[ \t]*\n[ \t]*", "\n", value)
    value = re.sub(r"\n{3,}", "\n\n", value)
    return value.strip()


def _apply_ocr_layout_cleanup(
    text: str,
    paragraphs: list[tuple[str, float]] | None,
) -> tuple[str, list[tuple[str, float]] | None]:
    if paragraphs is None:
        return _clean_ocr_layout_artifacts(text), None

    cleaned: list[tuple[str, float]] = []
    for raw_text, height in paragraphs:
        if not str(raw_text or "").strip():
            cleaned.append((str(raw_text or ""), height))
            continue
        block = _clean_ocr_layout_artifacts(raw_text)
        parts = [part.strip() for part in re.split(r"\n\s*\n", block) if part.strip()]
        if parts:
            cleaned.extend((part, height) for part in parts)
        else:
            cleaned.append((block, height))
    return "\n\n".join(t for t, _ in cleaned if str(t).strip()), cleaned


_REPEATED_HEADER_MARK = "[HEADER REPETITIV]"
_REPEATED_FOOTER_MARK = "[FOOTER REPETITIV]"


def _normalize_repeated_hf_text(text: str) -> str:
    value = unicodedata.normalize("NFKD", str(text or ""))
    value = "".join(ch for ch in value if not unicodedata.combining(ch))
    value = value.lower()
    value = re.sub(r"\d+", "#", value)
    value = re.sub(r"[^a-z0-9#ăâîșț]+", " ", value, flags=re.IGNORECASE)
    return re.sub(r"\s+", " ", value).strip()


def _repeated_hf_min_hits(page_count: int) -> int:
    if page_count <= 1:
        return 999999
    if page_count <= 3:
        return 2
    return max(3, (page_count * 2 + 4) // 5)  # ceil(40%)


def _bbox_vertical_center(paragraph: dict, page_height: int) -> float | None:
    bbox = list(paragraph.get("layout_bbox") or paragraph.get("bbox") or [])
    if len(bbox) < 4:
        return None
    try:
        y = float(bbox[1] or 0)
        h_or_bottom = float(bbox[3] or 0)
    except (TypeError, ValueError):
        return None
    if h_or_bottom <= 0:
        return None
    # Most engines store [x, y, w, h]. Some VLM payloads can leak [x1,y1,x2,y2].
    bottom = h_or_bottom if (h_or_bottom > y and y + h_or_bottom > page_height * 1.15) else y + h_or_bottom
    return (y + bottom) / 2.0


def _repeated_hf_zone(paragraph: dict, page_height: int) -> str:
    kind = str(paragraph.get("kind") or "").lower().replace("_", "-").replace(" ", "-")
    if kind in {"page-header", "pageheader", "header"}:
        return "header"
    if kind in {"page-footer", "pagefooter", "footer", "footnote"}:
        return "footer"
    center = _bbox_vertical_center(paragraph, page_height)
    if center is None:
        return ""
    if center <= page_height * 0.14:
        return "header"
    if center >= page_height * 0.86:
        return "footer"
    return ""


def _mark_repeated_hf_text(text: str, zone: str) -> str:
    clean = str(text or "").strip()
    if not clean:
        return clean
    marker = _REPEATED_HEADER_MARK if zone == "header" else _REPEATED_FOOTER_MARK
    if clean.startswith(marker):
        return clean
    return f"{marker} {clean}"


def _annotate_repeated_header_footer(
    paged: PagedOCRResult | None,
    *,
    remove: bool = False,
    join_hyphenated_line_breaks: bool = True,
) -> tuple[str, list[tuple[str, float]] | None]:
    """Mark repeated top/bottom texts as headers/footers in TXT/DOCX output.

    Annotation markers stay out of the OCR geometry. Explicit removal also
    removes the paragraphs from structured exports and the preview sidecar.
    """
    if paged is None or len(paged.pages or []) < 2:
        return (str(getattr(paged, "text", "") or ""), None)

    candidates: list[tuple[int, int, str, str]] = []  # page_idx, para_idx, zone, norm
    pages_by_norm: dict[tuple[str, str], set[int]] = {}
    for page_idx, page in enumerate(paged.pages):
        page_height = max(1, int(getattr(page, "layout_height_px", 0) or getattr(page, "height_px", 0) or 1))
        for para_idx, paragraph in enumerate(page.paragraphs or []):
            text = str(paragraph.get("text") or "").strip()
            if not text:
                continue
            kind = str(paragraph.get("kind") or "").lower()
            if kind in {"table", "figure", "stamp"} or text.startswith(("[FIGURĂ:", "[ȘTAMPILĂ]")):
                continue
            zone = _repeated_hf_zone(paragraph, page_height)
            if not zone:
                continue
            norm = _normalize_repeated_hf_text(text)
            if len(norm) < 3 and norm != "#":
                continue
            candidates.append((page_idx, para_idx, zone, norm))
            pages_by_norm.setdefault((zone, norm), set()).add(page_idx)

    min_hits = _repeated_hf_min_hits(len(paged.pages))
    repeated = {
        (zone, norm)
        for (zone, norm), page_idxs in pages_by_norm.items()
        if len(page_idxs) >= min_hits
    }
    if not repeated:
        return (paged.text, None)

    marked: dict[tuple[int, int], str] = {
        (page_idx, para_idx): zone
        for page_idx, para_idx, zone, norm in candidates
        if (zone, norm) in repeated
    }
    annotated_pages: list[PageOCR] = []
    page_texts: list[str] = []

    for page_idx, page in enumerate(paged.pages):
        paragraphs: list[dict] = []
        raw_page_texts: list[str] = []
        for para_idx, paragraph in enumerate(page.paragraphs or []):
            next_para = dict(paragraph)
            text = str(next_para.get("text") or "").strip()
            zone = marked.get((page_idx, para_idx))
            if zone and text:
                if remove:
                    continue
                text = _mark_repeated_hf_text(text, zone)
                next_para["text"] = text
                next_para["kind"] = "paragraph"
            if text:
                raw_page_texts.append(text)
            paragraphs.append(next_para)
        if raw_page_texts:
            page_texts.append("\n".join(raw_page_texts))
        annotated_pages.append(PageOCR(
            page=page.page,
            original_page=page.original_page,
            rotation_applied=page.rotation_applied,
            width_px=page.width_px,
            height_px=page.height_px,
            layout_width_px=page.layout_width_px,
            layout_height_px=page.layout_height_px,
            source_to_layout=page.source_to_layout,
            skipped_blank=page.skipped_blank,
            paragraphs=paragraphs,
            words=list(page.words or []),
            table_regions=list(page.table_regions or []),
            figure_regions=list(page.figure_regions or []),
            stamp_regions=list(page.stamp_regions or []),
        ))
        if hasattr(page, "geometry_transformed"):
            annotated_pages[-1].geometry_transformed = page.geometry_transformed
            annotated_pages[-1].geometry_mapped = page.geometry_mapped

    annotated = PagedOCRResult(text="\n\n".join(page_texts), pages=annotated_pages)
    if remove:
        for page in annotated_pages:
            page.words = []
        paged.pages = annotated_pages
        paged.text = annotated.text
    return annotated.text, _paged_layout_to_docx_paragraphs(
        annotated,
        join_hyphenated_line_breaks=join_hyphenated_line_breaks,
    )


# Fișier log global pentru traceback-uri de eroare. Pus în folderul de date al
# aplicației ca să supraviețuiască curățării temp-ului și să fie ușor de găsit.
_LOG_PATH = _runtime_logs_dir() / "batchocr_errors.log"


def _layout_region_classes(template: dict | None) -> list[dict]:
    if not isinstance(template, dict):
        return []
    return [
        region for region in (template.get("region_classes") or [])
        if isinstance(region, dict) and region.get("name")
    ]


def _uppercase_ratio(text: str) -> float:
    letters = [ch for ch in str(text or "") if ch.isalpha()]
    if not letters:
        return 0.0
    upper = sum(1 for ch in letters if ch.upper() == ch and ch.lower() != ch)
    return upper / len(letters)


def _matches_contains_any(text: str, values) -> bool:
    haystack = str(text or "").casefold()
    return any(str(value or "").casefold() in haystack for value in (values or []))


def _layout_region_matches(text: str, detect_when: dict) -> bool:
    if not isinstance(detect_when, dict):
        return False
    line_regex = detect_when.get("line_regex")
    if line_regex:
        try:
            if re.search(str(line_regex), text or "", flags=re.IGNORECASE):
                return True
        except re.error:
            return False
    contains_any = detect_when.get("contains_any")
    if contains_any and not _matches_contains_any(text, contains_any):
        return False
    if detect_when.get("uppercase_ratio_high") and _uppercase_ratio(text) < 0.55:
        return False
    return bool(contains_any or detect_when.get("uppercase_ratio_high"))


def _classify_layout_paragraphs(page: dict, template: dict | None) -> None:
    """Apply template region-class hints to a sidecar-like page dict."""
    regions = sorted(
        _layout_region_classes(template),
        key=lambda item: int(item.get("priority", 0) or 0),
        reverse=True,
    )
    paragraphs = page.get("paragraphs") if isinstance(page, dict) else None
    if not isinstance(paragraphs, list):
        return
    for para in paragraphs:
        if not isinstance(para, dict):
            continue
        text = str(para.get("text") or "")
        for region in regions:
            name = str(region.get("name") or "")
            detect_when = region.get("detect_when") or {}
            if _layout_region_matches(text, detect_when):
                para["layout_class"] = name
                if name in {
                    "act_title",
                    "act_subtitle",
                    "article_start",
                    "signature_block",
                    "date_and_number",
                    "table_or_tabular_list",
                }:
                    para["kind"] = name
                break


def _apply_layout_template_to_paged_result(
    paged: "PagedOCRResult | None",
    template: dict | None,
) -> "PagedOCRResult | None":
    if paged is None or not template:
        return paged
    for page in paged.pages:
        _classify_layout_paragraphs({"paragraphs": page.paragraphs}, template)
    return paged


def _engine_has_native_paged_ocr(engine: OCREngineBase) -> bool:
    """True when an engine overrides OCREngineBase.process_pdf_paged.

    Engines that inherit the fallback only call process_pdf() and return no
    page data. Re-running that fallback after structured OCR doubles the OCR
    time without producing a useful sidecar, so we skip the post-OCR preview
    sidecar pass for those engines.
    """
    return type(engine).process_pdf_paged is not OCREngineBase.process_pdf_paged


def _paged_layout_to_docx_paragraphs(
    paged: PagedOCRResult,
    join_hyphenated_line_breaks: bool = True,
) -> list[tuple[str, float]]:
    """Convert paged OCR result into DOCX blocks.

    OCR engines often return individual LINES, not paragraphs.  We merge
    consecutive body-text lines that belong together (normal spacing, same
    column) and only split on headings, large gaps, or column shifts."""

    def is_noise(text: str, bbox: list, page_w: int, page_h: int) -> bool:
        s = str(text or "").strip()
        if not s:
            return True
        if s in {"|", "—", "-", "_", ".", "…"}:
            return True
        compact = re.sub(r"[\W_]+", "", s, flags=re.UNICODE)
        if not compact:
            return True
        x, y, w, h = [int(v or 0) for v in (bbox + [0, 0, 0, 0])[:4]]
        if len(compact) <= 1:
            return True
        if y < page_h * 0.06 and x > page_w * 0.65 and len(compact) <= 4:
            return True
        if y > page_h * 0.85 and len(compact) <= 3 and h < page_h * 0.01:
            return True
        return False

    blocks: list[tuple[str, float]] = []
    for page in paged.pages:
        items = page.paragraphs or []
        page_w = int(getattr(page, "layout_width_px", 0) or getattr(page, "width_px", 0) or 1)
        page_h = int(getattr(page, "layout_height_px", 0) or getattr(page, "height_px", 0) or 1)

        # Build structured items: (text, kind, x, y, w, h_px)
        struct: list[dict] = []
        for p in items:
            txt = str(p.get("text", "")).strip()
            bbox = list(p.get("layout_bbox") or p.get("bbox") or [])
            if is_noise(txt, bbox, page_w, page_h):
                continue
            x, y, w, h_px = [int(v or 0) for v in (bbox + [0, 0, 0, 0])[:4]]
            kind = p.get("kind", "")
            struct.append({"text": txt, "kind": kind, "x": x, "y": y, "w": w, "h": h_px})

        if not struct:
            continue

        struct = order_layout_items(struct, page_w, page_h)

        # Calculate median line height
        heights = [max(1, it["h"]) for it in struct]
        median_h = sorted(heights)[len(heights) // 2] if heights else 20

        # Median X position of lines (for indentation detection)
        xs = sorted(it["x"] for it in struct)
        median_x = xs[len(xs) // 2] if xs else 0

        # Statistical gap threshold: compute gaps, use median + IQR
        gaps: list[int] = []
        for i in range(1, len(struct)):
            g = max(0, struct[i]["y"] - (struct[i-1]["y"] + struct[i-1]["h"]))
            gaps.append(g)
        if gaps:
            sg = sorted(gaps)
            median_gap = sg[len(sg) // 2]
            q75 = sg[int(len(sg) * 0.75)]
            q25 = sg[int(len(sg) * 0.25)]
            iqr_gap = max(1, q75 - q25)
        else:
            median_gap, iqr_gap = 10, 5
        para_threshold = max(8, int(median_gap * 1.5 + iqr_gap * 0.3))

        # Merge consecutive body lines into paragraphs
        merged: list[dict] = []
        for it in struct:
            kind = str(it.get("kind") or "").lower().replace("_", "-")
            is_heading = kind in {"heading", "section-header", "title", "act-title", "act-subtitle"}
            is_table = (
                kind in {"table", "table-or-tabular-list"}
                or (it["text"].startswith("|") and "|" in it["text"])
            )
            # Clase semantice din șablonul layout care încep un bloc nou
            # (granițe legale: articol, semnături, dată/număr act).
            is_boundary = kind in {"article-start", "signature-block", "date-and-number"}
            is_indented = (it["x"] - median_x) > page_w * 0.04  # 4% indentation

            if not merged:
                merged.append({"text": it["text"], "kind": it["kind"], "h": it["h"],
                               "_x": it["x"], "_bottom": it["y"] + it["h"], "_w": it["w"],
                               "_locked": is_heading or is_table})
                continue

            prev = merged[-1]
            if prev.get("_locked"):
                merged.append({"text": it["text"], "kind": it["kind"], "h": it["h"],
                               "_x": it["x"], "_bottom": it["y"] + it["h"], "_w": it["w"],
                               "_locked": is_heading or is_table})
                continue

            if is_heading or is_table:
                merged.append({"text": it["text"], "kind": it["kind"], "h": it["h"],
                               "_x": it["x"], "_bottom": it["y"] + it["h"], "_w": it["w"],
                               "_locked": True})
                continue

            gap = max(0, it["y"] - prev["_bottom"])
            y_rewind = it["y"] < prev["_bottom"] - median_h * 0.5
            x_shift = abs(it["x"] - prev.get("_x", it["x"]))
            prev_short = prev.get("_w", 0) < page_w * 0.45

            # Statistical threshold + indentation + column shift + short-line ending
            if (y_rewind or gap > para_threshold or is_indented or is_boundary
                or prev_short or x_shift > page_w * 0.20):
                merged.append({"text": it["text"], "kind": it["kind"], "h": it["h"],
                               "_x": it["x"], "_bottom": it["y"] + it["h"], "_w": it["w"]})
            else:
                prev["text"] = _merge_ocr_line_fragments(
                    prev["text"],
                    it["text"],
                    join_hyphenated_line_breaks=join_hyphenated_line_breaks,
                )
                prev["_bottom"] = it["y"] + it["h"]
                prev["_x"] = it["x"]
                prev["_w"] = max(prev.get("_w", 0), it["w"])

        # Convert merged items to blocks
        for it in merged:
            text = it["text"].strip()
            kind = str(it.get("kind") or "").lower().replace("_", "-")
            h = 22.0 if kind in {"heading", "section-header", "title", "act-title", "act-subtitle"} else 10.0
            blocks.append((text, h))

        # End of page
        if merged:
            blocks.append(("", docx_writer.PAGE_BREAK_HEIGHT))

    while blocks and not blocks[-1][0].strip():
        blocks.pop()
    return blocks


def _is_markdown_table_block(text: str) -> bool:
    lines = [line.strip() for line in str(text or "").splitlines() if line.strip()]
    table_lines = [line for line in lines if line.startswith("|") and line.endswith("|")]
    return len(table_lines) >= 2 and len(table_lines) == len(lines)


def _transform_preserving_markdown_tables(text: str, transform) -> str:
    """Apply a text transform without touching markdown table blocks."""
    chunks = re.split(r"(\n\s*\n)", str(text or ""))
    out: list[str] = []
    pending: list[str] = []

    def flush_pending() -> None:
        nonlocal pending
        if not pending:
            return
        block = "".join(pending)
        out.append(block if _is_markdown_table_block(block) else transform(block))
        pending = []

    for chunk in chunks:
        if re.fullmatch(r"\n\s*\n", chunk or ""):
            flush_pending()
            out.append(chunk)
        else:
            pending.append(chunk)
    flush_pending()
    return "".join(out)


def _synchronize_restored_paragraphs(paged, restored_text: str) -> None:
    """Project contextual diacritics from the final text onto OCR geometry.

    OCR paragraphs can be single lines, so correcting them independently loses
    the context that restored va/sa in the continuous exported text.
    """
    token_pattern = re.compile(r"[^\W\d_]+", re.UNICODE)

    def key(value):
        return "".join(c for c in unicodedata.normalize("NFD", value) if not unicodedata.combining(c))

    source_tokens = []
    paragraphs = []
    for page in paged.pages:
        for paragraph in page.paragraphs or []:
            if not isinstance(paragraph, dict):
                continue
            original = str(paragraph.get("text") or "")
            index = len(paragraphs)
            paragraphs.append((page, paragraph, original))
            source_tokens.extend((index, match) for match in token_pattern.finditer(original))
    target_tokens = list(token_pattern.finditer(restored_text))
    before = [key(match.group()) for _, match in source_tokens]
    after = [key(match.group()) for match in target_tokens]
    replacements = {}
    blocks = [(0, 0, len(before))] if before == after else SequenceMatcher(None, before, after).get_matching_blocks()
    for first, second, count in blocks:
        for offset in range(count):
            index, match = source_tokens[first + offset]
            value = target_tokens[second + offset].group()
            if value != match.group():
                replacements.setdefault(index, []).append((match.start(), match.end(), value))
    for index, edits in replacements.items():
        page, paragraph, original = paragraphs[index]
        for start, end, value in reversed(edits):
            original = original[:start] + value + original[end:]
        paragraph["text"] = original
        page.words = []


def _log_error(context: str, exc: BaseException) -> str:
    """Scrie traceback complet în log și returnează un mesaj scurt pentru UI."""
    tb = traceback.format_exc()
    timestamp = datetime.now().isoformat(timespec="seconds")
    try:
        _LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
        with open(_LOG_PATH, "a", encoding="utf-8") as f:
            f.write(f"\n===== {timestamp} | {context} =====\n{tb}\n")
    except Exception:
        pass  # logging nu trebuie să blocheze procesarea
    return f"{type(exc).__name__}: {exc}  (detalii în {_LOG_PATH})"


# ---------------------------------------------------------------------------
# Modele de date
# ---------------------------------------------------------------------------

class Status(Enum):
    PENDING = auto()
    PROCESSING = auto()
    COMPLETED = auto()
    SKIPPED = auto()
    EMPTY = auto()
    FAILED = auto()


@dataclass
class FileResult:
    status: Status
    lines: int = 0
    error: str = ""


@dataclass
class PDFFile:
    path: Path
    relative_path: str       # afișat în UI (include numele folderului sursă)
    dest_base: Path          # cale destinație FĂRĂ extensie
    status: Status = Status.PENDING
    lines: int = 0
    error: str = ""


# ---------------------------------------------------------------------------
# Mesaje pentru Queue (worker → UI)
# ---------------------------------------------------------------------------

@dataclass
class MsgFilesDiscovered:
    files: list[PDFFile]


@dataclass
class MsgFileUpdate:
    index: int
    status: Status
    lines: int = 0
    error: str = ""
    label: str = ""
    progress: float | None = None
    processed_units: int | None = None
    total_units: int | None = None
    current_page: int | None = None


@dataclass
class MsgComplete:
    pass


# ---------------------------------------------------------------------------
# Discovery (module-level) — folosibilă și fără BatchProcessor (ex: UI pre-scan)
# ---------------------------------------------------------------------------

_NATURAL_CHUNK_RE = re.compile(r"(\d+)")


def _natural_path_key(value: str) -> tuple:
    """Natural sort key for paths: folder 2 before folder 10."""
    parts = Path(str(value)).parts or (str(value),)
    key = []
    for part in parts:
        chunks = []
        for chunk in _NATURAL_CHUNK_RE.split(part):
            if not chunk:
                continue
            if chunk.isdigit():
                chunks.append((1, int(chunk), chunk))
            else:
                chunks.append((0, chunk.casefold()))
        key.append(tuple(chunks))
    return tuple(key)


def discover_files(
    source_dirs: list[str],
    dest_dir: str | None,
    input_kinds: list[str] | None = None,
) -> list[PDFFile]:
    """Module-level discovery. Mirrors BatchProcessor._discover_pdfs but
    callable without constructing a full processor (e.g., for UI pre-scan)."""
    kinds = [k.lower() for k in (input_kinds or []) if k.lower() in INPUT_KINDS]
    if not kinds:
        kinds = list(INPUT_KINDS)
    allowed: set[str] = set()
    if "pdf" in kinds:
        allowed |= PDF_EXTENSIONS
    if "image" in kinds:
        allowed |= IMAGE_EXTENSIONS

    results: list[PDFFile] = []
    inline = dest_dir is None or str(dest_dir).strip() == ""
    dest_path = None if inline else Path(dest_dir)
    seen_sources: set[str] = set()
    destination_sources: dict[str, Path] = {}

    def add_file(source: Path, display_rel: str, dest_base: Path) -> None:
        source_key = os.path.normcase(str(source.resolve()))
        if source_key in seen_sources:
            return
        destination_key = os.path.normcase(str(dest_base.resolve()))
        previous = destination_sources.get(destination_key)
        if previous is not None:
            raise ValueError(
                f"Fișierele {previous} și {source} au aceeași destinație: {dest_base}. "
                "Alegeți surse sau nume de fișiere distincte."
            )
        seen_sources.add(source_key)
        destination_sources[destination_key] = source
        results.append(PDFFile(path=source, relative_path=display_rel, dest_base=dest_base))

    for src_raw in source_dirs:
        source = Path(src_raw)
        if source.is_file():
            ext = source.suffix.lower()
            if ext not in SUPPORTED_INPUT_EXTS or ext not in allowed:
                continue
            folder_name = source.parent.name or source.stem
            rel = Path(source.name)
            display_rel = (Path(folder_name) / rel).as_posix()
            dest_rel = Path(folder_name) / rel.with_suffix("")
            dest_base = source.with_suffix("") if inline else (dest_path / dest_rel)
            add_file(source, display_rel, dest_base)
            continue

        if not source.is_dir():
            continue

        folder_name = source.name
        excluded_dest = None
        if dest_path is not None:
            resolved_source, resolved_dest = source.resolve(), dest_path.resolve()
            if resolved_dest != resolved_source and resolved_dest.is_relative_to(resolved_source):
                excluded_dest = resolved_dest
        for root, _dirs, filenames in os.walk(source):
            _dirs[:] = [
                name for name in _dirs
                if name != ".batchocr_cache"
                and (excluded_dest is None or (Path(root) / name).resolve() != excluded_dest)
            ]
            for fname in sorted(filenames):
                if fname.lower().endswith(searchable_pdf.SEARCHABLE_PDF_SUFFIX):
                    continue
                ext = Path(fname).suffix.lower()
                if ext not in allowed:
                    continue
                full_path = Path(root) / fname
                rel = full_path.relative_to(source)
                display_rel = (Path(folder_name) / rel).as_posix()
                dest_rel = Path(folder_name) / rel.with_suffix("")
                dest_base = full_path.with_suffix("") if inline else (dest_path / dest_rel)
                add_file(full_path, display_rel, dest_base)

    results.sort(key=lambda f: _natural_path_key(f.relative_path))
    return results


def _build_working_pdf(
    src_path: str,
    included_pages: list[int] | None,
    rotations: dict[int, int] | None,
    dpi: int = 300,
) -> str:
    """Select and rotate original PDF pages or normalized image/TIFF frames."""
    import fitz
    import io
    from PIL import Image, ImageOps

    if included_pages is None and not rotations:
        return src_path
    count = _pdf_page_count(Path(src_path))
    pages = included_pages if included_pages is not None else list(range(1, count + 1))
    if not pages or any(p < 1 or p > count for p in pages):
        raise ValueError("Selecția paginilor este goală sau conține pagini inexistente")
    if any(int(value) % 90 for value in (rotations or {}).values()):
        raise ValueError("Rotația paginii trebuie să fie un multiplu de 90 de grade")
    tmp_name = None
    try:
        with fitz.open() as dst:
            if Path(src_path).suffix.lower() in IMAGE_EXTENSIONS:
                resolution = max(120, min(600, int(dpi)))
                with Image.open(src_path) as source:
                    for p1 in pages:
                        source.seek(p1 - 1)
                        image = ImageOps.exif_transpose(source.copy())
                        if image.mode in ("RGBA", "LA") or "transparency" in image.info:
                            rgba = image.convert("RGBA")
                            image = Image.alpha_composite(Image.new("RGBA", rgba.size, "white"), rgba).convert("RGB")
                        elif image.mode != "RGB":
                            image = image.convert("RGB")
                        with image:
                            buffer = io.BytesIO()
                            image.save(buffer, format="PNG")
                            page = dst.new_page(width=image.width * 72 / resolution, height=image.height * 72 / resolution)
                            page.insert_image(page.rect, stream=buffer.getvalue())
                            page.set_rotation(int((rotations or {}).get(p1, 0)) % 360)
            else:
                with fitz.open(src_path) as src:
                    for p1 in pages:
                        dst.insert_pdf(src, from_page=p1 - 1, to_page=p1 - 1)
                        dst[-1].set_rotation((dst[-1].rotation + int((rotations or {}).get(p1, 0))) % 360)
            fd, tmp_name = tempfile.mkstemp(suffix=".pdf")
            os.close(fd)
            dst.save(tmp_name)
    except Exception:
        if tmp_name:
            Path(tmp_name).unlink(missing_ok=True)
        raise
    return tmp_name


def _is_pdf_path(path: Path) -> bool:
    return path.suffix.lower() in PDF_EXTENSIONS


def _source_signature(path: str | Path) -> dict | None:
    try:
        stat = Path(path).stat()
    except OSError:
        return None
    return {"size": stat.st_size, "mtime_ns": stat.st_mtime_ns}


def _pdf_page_count(path: Path) -> int:
    import fitz
    if path.suffix.lower() in IMAGE_EXTENSIONS:
        from PIL import Image
        with Image.open(path) as image:
            return int(getattr(image, "n_frames", 1)) if path.suffix.lower() in {".tif", ".tiff"} else 1

    doc = fitz.open(str(path))
    try:
        return int(doc.page_count)
    finally:
        doc.close()


def _parse_page_range_token(token: str, page_count: int) -> list[int]:
    pages: list[int] = []
    for part in str(token or "").split(","):
        item = part.strip()
        if not item:
            continue
        if "-" in item:
            raw_a, raw_b = item.split("-", 1)
            try:
                a = int(raw_a.strip())
                b = int(raw_b.strip())
            except ValueError:
                raise ValueError(f"Interval de pagini invalid: {item}") from None
            if min(a, b) < 1 or max(a, b) > page_count:
                raise ValueError(f"Intervalul {item} depășește cele {page_count} pagini ale sursei")
            lo, hi = min(a, b), max(a, b)
            pages.extend(range(lo, hi + 1))
            continue
        try:
            n = int(item)
        except ValueError:
            raise ValueError(f"Număr de pagină invalid: {item}") from None
        if not 1 <= n <= page_count:
            raise ValueError(f"Pagina {n} nu există în sursa cu {page_count} pagini")
        pages.append(n)
    seen: set[int] = set()
    return [p for p in pages if not (p in seen or seen.add(p))]


def _parse_split_ranges(raw: str, page_count: int) -> list[list[int]]:
    """Parse scanner split ranges: `1-3;4-7,9` -> [[1,2,3], [4,5,6,7,9]]."""
    ranges: list[list[int]] = []
    for segment in str(raw or "").split(";"):
        pages = _parse_page_range_token(segment, page_count)
        if pages:
            ranges.append(pages)
    return ranges


def _blank_page_split_ranges(path: Path, ink_threshold: float = 0.0015) -> list[list[int]]:
    """Split PDF or TIFF at blank separator pages, excluding the separators."""
    from .ocr_engines import _iter_pages_as_images
    from .preprocessing import is_blank_page
    ranges: list[list[int]] = []
    current: list[int] = []
    iterator = _iter_pages_as_images(str(path), 72)
    try:
        for idx, image in enumerate(iterator, start=1):
            with image:
                blank = is_blank_page(image, ink_ratio_threshold=ink_threshold)
            if blank:
                if current:
                    ranges.append(current)
                    current = []
            else:
                current.append(idx)
        if current:
            ranges.append(current)
        return ranges
    finally:
        iterator.close()


def _duplex_rotations(page_count: int, mode: str) -> dict[int, int]:
    mode = str(mode or "none").lower()
    if mode not in {"even180", "odd180"}:
        return {}
    start = 2 if mode == "even180" else 1
    return {p: 180 for p in range(start, page_count + 1, 2)}


def _merge_rotations(*items: dict[int, int] | None) -> dict[int, int]:
    merged: dict[int, int] = {}
    for item in items:
        for page, deg in (item or {}).items():
            total = (merged.get(int(page), 0) + int(deg)) % 360
            if total:
                merged[int(page)] = total
            else:
                merged.pop(int(page), None)
    return merged


def _intersect_page_lists(pages: list[int], allowed: list[int] | None) -> list[int]:
    if allowed is None:
        return pages
    allowed_set = set(allowed)
    return [p for p in pages if p in allowed_set]


def _part_dest_base(dest_base: Path, part_idx: int, total_parts: int) -> Path:
    if total_parts <= 1:
        return dest_base
    return dest_base.with_name(f"{dest_base.name}_part{part_idx:02d}")


def _clamp_progress(value: float) -> float:
    return max(0.0, min(100.0, float(value)))


def _format_page_progress(done: int, total: int) -> str:
    total = max(1, int(total or 1))
    done = max(0, min(total, int(done or 0)))
    unit = "pagină" if total == 1 else "pagini"
    return f"{done}/{total} {unit}"


def _segment_page_units(
    is_pdf: bool,
    page_count: int,
    included: list[int] | None,
    segment_pages: list[int] | None,
) -> int:
    if page_count <= 0:
        return 1
    if segment_pages is not None:
        return max(1, len(segment_pages))
    if included is not None:
        return max(1, len(included))
    return max(1, int(page_count or 1))


def _segment_page_sequence(
    is_pdf: bool,
    page_count: int,
    included: list[int] | None,
    segment_pages: list[int] | None,
) -> list[int]:
    if page_count <= 0:
        return [1]
    pages = segment_pages if segment_pages is not None else included
    if pages is None:
        pages = list(range(1, max(1, int(page_count or 1)) + 1))
    clean: list[int] = []
    for page in pages:
        try:
            page_no = int(page)
        except (TypeError, ValueError):
            continue
        if page_no > 0 and (page_count <= 0 or page_no <= page_count):
            clean.append(page_no)
    return clean or [1]


# ---------------------------------------------------------------------------
# BatchProcessor  (suportă MULTIPLE foldere sursă)
# ---------------------------------------------------------------------------

class BatchProcessor:
    """Procesare batch PDF → TXT cu Tesseract, concurent, din mai multe foldere."""

    def __init__(
        self,
        source_dirs: list[str],
        dest_dir: str | None,
        spell_correction: bool = True,
        output_formats: list[str] | None = None,
        docx_format_level: int = 0,
        engine_name: str = "tesseract",
        overwrite: bool = False,
        exclude_header_footer: bool = False,
        header_ratio: float = 0.04,
        footer_ratio: float = 0.04,
        header_first_only: bool = False,
        footer_first_only: bool = False,
        remove_detected_header_footer: bool = False,
        preview_state: dict[str, dict] | None = None,
        file_selection: list[str] | None = None,
        input_kinds: list[str] | None = None,
        pdf_output_mode: str = searchable_pdf.PDF_MODE_SEARCHABLE,
        pdf_text_policy: str = searchable_pdf.PDF_TEXT_POLICY_OCR,
        pdf_optimize: str = searchable_pdf.PDF_OPTIMIZE_STANDARD,
        preprocessing_options: dict | None = None,
        ocr_languages: str | list[str] | None = None,
        anonymize_options: dict | None = None,
        docling_ocr_backend: str = "auto",
        join_hyphenated_line_breaks: bool = True,
        layout_template_id: str = "",
        restore_diacritics: bool = False,
        max_workers: int | None = None,
        queue: Queue | None = None,
    ):
        self.source_dirs = [Path(d) for d in source_dirs]
        # dest_dir None/gol → output lângă fișierul sursă
        self.dest_dir: Path | None = Path(dest_dir) if dest_dir else None
        self.spell_correction = spell_correction
        self.restore_diacritics = bool(restore_diacritics)
        self.engine_name = canonical_engine_id(engine_name or "tesseract")
        self.docling_ocr_backend = str(docling_ocr_backend or "auto").strip().lower()
        self.overwrite = overwrite
        self.exclude_header_footer = exclude_header_footer
        self.header_ratio = header_ratio
        self.footer_ratio = footer_ratio
        self.header_first_only = bool(header_first_only)
        self.footer_first_only = bool(footer_first_only)
        self.remove_detected_header_footer = bool(remove_detected_header_footer)
        self.preview_state: dict = preview_state or {}
        self.pdf_output_mode = (pdf_output_mode or searchable_pdf.PDF_MODE_SEARCHABLE).lower()
        self.pdf_text_policy = (pdf_text_policy or searchable_pdf.PDF_TEXT_POLICY_OCR).lower()
        self.pdf_optimize = (pdf_optimize or searchable_pdf.PDF_OPTIMIZE_STANDARD).lower()
        self.preprocessing_options = self._normalize_preprocessing_options(preprocessing_options)
        self.anonymize_options = normalize_anonymize_options(anonymize_options)
        self.join_hyphenated_line_breaks = bool(join_hyphenated_line_breaks)
        self.layout_template_id = str(layout_template_id or "").strip()
        self.layout_template = (
            get_layout_template(self.layout_template_id) if self.layout_template_id else None
        )
        self.ocr_languages = normalize_tesseract_language_string(ocr_languages)
        self.file_selection: set[str] | None = (
            {str(Path(p)) for p in file_selection} if file_selection else None
        )

        # Validează & normalizează formatele; păstrează ordinea dar doar valori cunoscute.
        fmts = output_formats or ["txt"]
        self.output_formats: list[str] = [
            f.lower() for f in fmts if f.lower() in SUPPORTED_FORMATS
        ]
        if not self.output_formats:
            self.output_formats = ["txt"]

        # Nivel formatare DOCX: 0 plain, 1 lists, 2 sizes, 3 high-fi (pdf2docx)
        self.docx_format_level = max(0, min(3, int(docx_format_level)))

        # Filtru pe tipul fișierelor de input (aplicat atât la folder-walk cât și
        # la fișiere individuale). None / listă goală / listă invalidă → toate.
        kinds = [k.lower() for k in (input_kinds or []) if k.lower() in INPUT_KINDS]
        if not kinds:
            kinds = list(INPUT_KINDS)
        self.input_kinds: list[str] = kinds
        allowed: set[str] = set()
        if "pdf" in kinds:
            allowed |= PDF_EXTENSIONS
        if "image" in kinds:
            allowed |= IMAGE_EXTENSIONS
        self._allowed_exts: set[str] = allowed

        # Pe motoarele CPU (tesseract) paralelismul real e mărginit de semaforul
        # global din ocr_engines, deci putem ține câte un fișier per nucleu fără
        # oversubscribe — important pentru loturi de imagini cu o singură pagină,
        # unde paralelismul pe pagini nu ajută. Plafon la 16 ca să nu explodeze
        # numărul de thread-uri.
        default_workers = max(2, min(ocr_cpu_budget(), 16))
        self.max_workers = max_workers or default_workers
        if self.engine_name.lower() in {"docling", "rapidocr"}:
            self.max_workers = 1
        self.queue: Queue = queue or Queue()
        self._cancel_event = threading.Event()

    @staticmethod
    def _normalize_preprocessing_options(options: dict | None) -> dict:
        raw = options or {}
        try:
            dpi = int(raw.get("dpi", 300))
        except (TypeError, ValueError):
            dpi = 300
        dpi = max(120, min(600, dpi))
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
        enabled = bool(raw.get("enabled", True))
        raw_denoise_level = raw.get("denoise_level", raw.get("denoiseLevel", "light"))
        denoise_level = (
            raw_denoise_level
            if isinstance(raw_denoise_level, (int, float))
            else (str(raw_denoise_level or "light"))
        )
        normalized = {
            "enabled": enabled,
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
            "skip_blank_pages": bool(raw.get("skip_blank_pages", raw.get("skipBlankPages", False))),
            "split_on_blank_pages": bool(raw.get("split_on_blank_pages", raw.get("splitOnBlankPages", False))),
            "split_ranges": str(raw.get("split_ranges", raw.get("splitRanges", "")) or "").strip(),
            "duplex_rotate": str(raw.get("duplex_rotate", raw.get("duplexRotate", "none")) or "none"),
            "detect_tables": bool(raw.get("detect_tables", raw.get("tableDetect", False))),
            "detect_figures": bool(raw.get("detect_figures", raw.get("figureDetect", False))),
            "detect_stamps": bool(raw.get("detect_stamps", raw.get("stampDetect", False))),
            "remove_stamps": bool(raw.get("remove_stamps", raw.get("removeStamps", False))),
            "dpi": dpi,
        }
        if not enabled:
            normalized.update({
                "auto_rotate": False,
                "auto_crop": False,
                "remove_punch_holes": False,
                "deskew": False,
                "denoise": False,
                "binarize": False,
                "clahe": False,
                "sharpen": False,
                "illum_norm": False,
                "morph_open": False,
                "morph_repair": False,
                "upscale": 1.0,
            })
        return normalized

    # ------------------------------------------------------------------
    # Control
    # ------------------------------------------------------------------

    def run_in_thread(self) -> threading.Thread:
        t = threading.Thread(target=self._run, daemon=True)
        t.start()
        return t

    def cancel(self):
        self._cancel_event.set()

    @property
    def cancelled(self) -> bool:
        return self._cancel_event.is_set()

    def _emit_file_progress(
        self,
        index: int,
        label: str,
        progress: float,
        processed_units: int | None = None,
        total_units: int | None = None,
        current_page: int | None = None,
    ) -> None:
        if index < 0:
            return
        self.queue.put(MsgFileUpdate(
            index=index,
            status=Status.PROCESSING,
            label=str(label or "procesare"),
            progress=_clamp_progress(progress),
            processed_units=processed_units,
            total_units=total_units,
            current_page=current_page,
        ))

    # ------------------------------------------------------------------
    # Logica principală (rulează în worker thread)
    # ------------------------------------------------------------------

    def _split_segments(self, path: Path, page_count: int, included: list[int] | None) -> list:
        segments = [included]
        if page_count > 0:
            split_ranges = self.preprocessing_options.get("split_ranges", "")
            if split_ranges:
                parsed = _parse_split_ranges(str(split_ranges), page_count)
                segments = [_intersect_page_lists(pages, included) for pages in parsed]
                segments = [pages for pages in segments if pages]
            elif self.preprocessing_options.get("split_on_blank_pages"):
                parsed = _blank_page_split_ranges(path)
                segments = [_intersect_page_lists(pages, included) for pages in parsed]
                segments = [pages for pages in segments if pages]
        return segments

    def _prepare_output_plan(self, files: list[PDFFile]) -> None:
        """Reserve source and generated part names before any worker writes."""
        self._output_plan: dict = {}
        splitting = bool(
            self.preprocessing_options.get("split_ranges")
            or self.preprocessing_options.get("split_on_blank_pages")
        )
        if not splitting:
            return
        reserved = {
            os.path.normcase(str(item.dest_base.resolve())): item.path.resolve()
            for item in files
        }
        for item in files:
            if self.cancelled:
                return
            source = item.path.resolve()
            signature = _source_signature(item.path)
            included = (self.preview_state.get(str(item.path)) or {}).get("included_pages")
            if included is not None:
                included = [int(page) for page in included]
            page_count = _pdf_page_count(item.path)
            segments = self._split_segments(item.path, page_count, included)
            for part_index in range(1, len(segments) + 1):
                destination = _part_dest_base(item.dest_base, part_index, len(segments))
                key = os.path.normcase(str(destination.resolve()))
                previous = reserved.get(key)
                if previous is not None and previous != source:
                    raise ValueError(
                        f"Separarea fișierului {item.path} produce aceeași destinație "
                        f"ca {previous}: {destination}. Redenumiți una dintre surse."
                    )
                reserved[key] = source
            self._output_plan[os.path.normcase(str(source))] = {
                "signature": signature, "segments": segments,
            }

    def _run(self):
        try:
            files = self._discover_pdfs()
            self.queue.put(MsgFilesDiscovered(files))

            if not files:
                return
            self._prepare_output_plan(files)
            if self.cancelled:
                return

            engine = get_engine(
                self.engine_name,
                exclude_header_footer=self.exclude_header_footer,
                header_ratio=self.header_ratio,
                footer_ratio=self.footer_ratio,
                header_first_only=self.header_first_only,
                footer_first_only=self.footer_first_only,
                use_preprocessing=self.preprocessing_options["enabled"],
                preprocessing_options=self.preprocessing_options,
                skip_blank_pages=self.preprocessing_options["skip_blank_pages"],
                dpi=self.preprocessing_options["dpi"],
                languages=self.ocr_languages,
                ocr_backend=self.docling_ocr_backend,
            )
            corrector = SpellCorrector() if self.spell_correction else None

            with ThreadPoolExecutor(max_workers=self.max_workers) as pool:
                future_to_index = {}

                for i, pdf_file in enumerate(files):
                    if self.cancelled:
                        break
                    future = pool.submit(
                        self._process_one, i, engine, corrector, pdf_file
                    )
                    future_to_index[future] = i

                for future in as_completed(future_to_index):
                    idx = future_to_index[future]
                    try:
                        result: FileResult = future.result()
                    except Exception as e:
                        result = FileResult(Status.FAILED, error=str(e))

                    self.queue.put(MsgFileUpdate(
                        index=idx,
                        status=result.status,
                        lines=result.lines,
                        error=result.error,
                        progress=0 if result.status == Status.PENDING else 100,
                    ))
        except Exception as e:
            # Init errors (get_engine / SpellCorrector) ar fi blocat UI-ul
            # într-un "Procesare..." etern fără MsgComplete. Logăm și semnalizăm.
            msg = _log_error("BatchProcessor._run", e)
            self.queue.put(MsgFileUpdate(
                index=-1,
                status=Status.FAILED,
                error=f"Eroare inițializare: {msg}",
            ))
        finally:
            self.queue.put(MsgComplete())

    # ------------------------------------------------------------------
    # Procesare fișier individual (rulează în thread pool)
    # ------------------------------------------------------------------

    def _process_one(
        self,
        index: int,
        engine: OCREngineBase,
        corrector: SpellCorrector | None,
        pdf: PDFFile,
    ) -> FileResult:
        if self.cancelled:
            return FileResult(Status.PENDING)

        source_signature = _source_signature(pdf.path)
        self.queue.put(MsgFileUpdate(
            index=-1,
            status=Status.PROCESSING,
            error=pdf.relative_path,
        ))
        self._emit_file_progress(index, "pregătire", 1)

        is_pdf = _is_pdf_path(pdf.path)
        page_count = 0
        included: list[int] | None = None
        rotations: dict[int, int] = {}

        try:
            page_count = _pdf_page_count(pdf.path)
        except Exception as e:
            return FileResult(Status.FAILED, error=f"Nu pot citi paginile sursei: {e}")

        ps = self.preview_state.get(str(pdf.path))
        if ps:
            raw_rot = ps.get("rotations") or {}
            try:
                rotations = {int(k): int(v) for k, v in raw_rot.items()}
            except Exception:
                rotations = {}
            raw_included = ps.get("included_pages")
            if raw_included is not None:
                included = [int(p) for p in raw_included]
                if not included:
                    return FileResult(Status.EMPTY)

        if page_count > 0:
            rotations = _merge_rotations(
                rotations,
                _duplex_rotations(page_count, self.preprocessing_options.get("duplex_rotate", "none")),
            )

        planned = getattr(self, "_output_plan", {}).get(os.path.normcase(str(pdf.path.resolve())))
        if planned is not None:
            if planned["signature"] != source_signature:
                return FileResult(Status.FAILED, error="Fișierul sursă s-a modificat după planificarea separării; reluați procesarea.")
            segments = planned["segments"]
        else:
            try:
                segments = self._split_segments(pdf.path, page_count, included)
            except Exception as exc:
                return FileResult(Status.FAILED, error=f"Nu pot separa paginile: {exc}")

        if not segments:
            return FileResult(Status.EMPTY)

        segment_page_sequences = [
            _segment_page_sequence(is_pdf, page_count, included, segment_pages)
            for segment_pages in segments
        ]
        segment_units = [max(1, len(pages)) for pages in segment_page_sequences]
        processing_pages = [page for pages in segment_page_sequences for page in pages] or [1]
        total_units = max(1, sum(segment_units))
        completed_units = 0
        def current_page_for_done(done: int) -> int | None:
            if not is_pdf:
                return None
            idx = max(0, min(len(processing_pages) - 1, int(done or 0)))
            return processing_pages[idx]

        if is_pdf:
            self._emit_file_progress(
                index,
                _format_page_progress(0, total_units),
                3,
                processed_units=0,
                total_units=total_units,
                current_page=current_page_for_done(0),
            )
        else:
            self._emit_file_progress(index, "procesare imagine", 3)

        results: list[FileResult] = []
        for part_idx, segment_pages in enumerate(segments, start=1):
            if self.cancelled:
                return FileResult(Status.PENDING)
            working_pdf = str(pdf.path)
            cleanup_working = False
            dest_base = _part_dest_base(pdf.dest_base, part_idx, len(segments))
            units_for_part = segment_units[part_idx - 1]

            def emit_part_progress(
                label: str,
                local_progress: float,
                processed_units: int | None = None,
            ) -> None:
                local = max(0.0, min(1.0, float(local_progress or 0)))
                if processed_units is None:
                    processed_now = units_for_part if local >= 0.70 else 0
                else:
                    processed_now = max(0, min(units_for_part, int(processed_units or 0)))
                done_for_label = completed_units + processed_now
                if is_pdf:
                    page_label = _format_page_progress(done_for_label, total_units)
                    full_label = f"{label} · {page_label}" if label else page_label
                else:
                    full_label = label or "procesare imagine"
                progress = 5 + ((completed_units + units_for_part * local) / total_units) * 90
                self._emit_file_progress(
                    index,
                    full_label,
                    progress,
                    processed_units=done_for_label if is_pdf else None,
                    total_units=total_units if is_pdf else None,
                    current_page=current_page_for_done(done_for_label),
                )

            part_pdf = PDFFile(
                path=pdf.path,
                relative_path=pdf.relative_path if len(segments) == 1 else f"{pdf.relative_path} [part {part_idx}]",
                dest_base=dest_base,
            )
            try:
                if segment_pages is not None or rotations:
                    built = _build_working_pdf(str(pdf.path), included_pages=segment_pages, rotations=rotations, dpi=self.preprocessing_options["dpi"])
                    if built != str(pdf.path):
                        working_pdf = built
                        cleanup_working = True
                _copy_manual_preprocess_regions(str(pdf.path), working_pdf, rotations)
            except Exception as e:
                msg = _log_error(f"working_pdf for {pdf.path}", e)
                return FileResult(Status.FAILED, error=f"Nu pot pregăti paginile selectate: {msg}")

            try:
                results.append(
                    self._process_working_pdf(
                        engine,
                        corrector,
                        part_pdf,
                        working_pdf,
                        source_path=str(pdf.path),
                        page_map=segment_pages,
                        rotations=rotations,
                        source_signature=source_signature,
                        progress_callback=emit_part_progress,
                    )
                )
                if results[-1].status == Status.PENDING:
                    return results[-1]
                completed_units += units_for_part
                if is_pdf:
                    self._emit_file_progress(
                        index,
                        _format_page_progress(completed_units, total_units),
                        5 + (completed_units / total_units) * 90,
                        processed_units=completed_units,
                        total_units=total_units,
                        current_page=current_page_for_done(completed_units),
                    )
                else:
                    self._emit_file_progress(index, "imagine procesată", 95)
            finally:
                if cleanup_working:
                    try:
                        os.unlink(working_pdf)
                    except OSError:
                        pass
                    try:
                        wp = Path(str(working_pdf))
                        os.unlink(wp.with_suffix(wp.suffix + ".prepregions.json"))
                    except OSError:
                        pass

        failed = next((r for r in results if r.status == Status.FAILED), None)
        if failed:
            return failed
        if any(r.status == Status.COMPLETED for r in results):
            return FileResult(
                Status.COMPLETED,
                lines=sum(r.lines for r in results if r.status == Status.COMPLETED),
                error="; ".join(dict.fromkeys(r.error for r in results if r.error)),
            )
        if results and all(r.status == Status.SKIPPED for r in results):
            return FileResult(Status.SKIPPED)
        if results and all(r.status == Status.EMPTY for r in results):
            return FileResult(Status.EMPTY)
        return results[-1] if results else FileResult(Status.EMPTY)

    def _process_working_pdf(
        self,
        engine: OCREngineBase,
        corrector: SpellCorrector | None,
        pdf: PDFFile,
        working_pdf: str,
        source_path: str,
        page_map: list[int] | None = None,
        progress_callback=None,
        rotations: dict[int, int] | None = None,
        source_signature: dict | None = None,
    ) -> FileResult:
        source_signature = source_signature or _source_signature(source_path)

        def ensure_source_unchanged() -> None:
            if source_signature is not None and _source_signature(source_path) != source_signature:
                raise RuntimeError("Fișierul sursă s-a modificat în timpul procesării; reluați OCR pentru versiunea actuală.")

        def progress(label: str, local_progress: float, processed_units: int | None = None) -> None:
            if progress_callback is None:
                return
            try:
                progress_callback(label, local_progress, processed_units)
            except Exception:
                pass

        dest_paths = self._dest_paths_for(pdf)

        # Skip doar dacă TOATE formatele țintă există deja și sunt non-goale,
        # și user-ul nu a cerut suprascriere.
        if (
            not self.overwrite
            and all(d.exists() and d.stat().st_size > 0 for d in dest_paths)
        ):
            progress("există deja", 1.0)
            return FileResult(Status.SKIPPED)

        progress("pregătire output", 0.05)
        pdf.dest_base.parent.mkdir(parents=True, exist_ok=True)
        requested_formats = {
            fmt for fmt, path in zip(self.output_formats, dest_paths)
            if self.overwrite or not (path.is_file() and path.stat().st_size > 0)
        }
        docx_requested = "docx" in requested_formats
        txt_requested = "txt" in requested_formats
        html_requested = "html" in requested_formats
        md_requested = "md" in requested_formats
        json_requested = "json" in requested_formats
        pdf_requested = "pdf" in requested_formats
        txt_dest = pdf.dest_base.with_name(pdf.dest_base.name + ".txt")
        docx_dest = pdf.dest_base.with_name(pdf.dest_base.name + ".docx")
        html_dest = pdf.dest_base.with_name(pdf.dest_base.name + ".html")
        md_dest = pdf.dest_base.with_name(pdf.dest_base.name + ".md")
        json_dest = md_json_writer.json_output_path_for(pdf.dest_base)
        pdf_dest = searchable_pdf.output_path_for(pdf.dest_base)
        pdf_warning = ""
        docx_warning = ""
        pdf_skip_existing_text = (
            pdf_requested
            and not self.anonymize_options["enabled"]
            and self.pdf_text_policy == searchable_pdf.PDF_TEXT_POLICY_SKIP_TEXT
            and searchable_pdf.pdf_has_text_layer(working_pdf)
        )

        try:
            if (
                pdf_skip_existing_text
                and not txt_requested
                and not docx_requested
                and not html_requested
                and not md_requested
                and not json_requested
            ):
                progress("copiez PDF", 0.45)
                searchable_pdf.copy_pdf_output(
                    working_pdf,
                    pdf_dest,
                    pdf_mode=self.pdf_output_mode,
                    optimize=self.pdf_optimize,
                )
                progress("scriu output", 1.0)
                return FileResult(Status.COMPLETED, lines=0)

            # ── OCR ──
            # OCR structurat (cu înălțimi/paragraf) când cerem DOCX la nivel 2
            # SAU la nivel 3 în fallback (PDF fără layer text / pdf2docx eșuat).
            use_structured = (
                docx_requested
                and self.docx_format_level >= docx_writer.LEVEL_SIZES
            )
            manual_preprocess = _has_manual_preprocess_regions(source_path)
            paged: "PagedOCRResult | None" = None

            def run_engine_ocr(active_engine: OCREngineBase, active_engine_name: str):
                def engine_progress(done: int, total: int, label: str = "OCR") -> None:
                    local = 0.12 + 0.58 * (max(0, done) / max(1, total))
                    progress(label or "OCR", local, done)

                active_engine.set_progress_callback(engine_progress)
                try:
                    active_paged: "PagedOCRResult | None" = None
                    if _engine_has_native_paged_ocr(active_engine):
                        active_paged = active_engine.process_pdf_paged(working_pdf, page_map=page_map)
                        for page in active_paged.pages:
                            page.rotation_applied = int((rotations or {}).get(page.original_page, 0)) % 360
                        _apply_column_reading_order(active_paged, _load_manual_column_regions(source_path))
                        _apply_layout_template_to_paged_result(active_paged, self.layout_template)
                        active_paragraphs = (
                            _paged_layout_to_docx_paragraphs(
                                active_paged,
                                join_hyphenated_line_breaks=self.join_hyphenated_line_breaks,
                            )
                            if use_structured else None
                        )
                        active_text = active_paged.text
                    elif use_structured:
                        active_text = active_engine.process_pdf(working_pdf)
                        active_paragraphs = active_engine.process_pdf_structured(working_pdf)
                    else:
                        active_text = active_engine.process_pdf(working_pdf)
                        active_paragraphs = None
                    return active_text, active_paragraphs, active_paged
                finally:
                    active_engine.clear_progress_callback()

            progress("OCR", 0.12)
            text, paragraphs, paged = run_engine_ocr(engine, self.engine_name)
            if self.cancelled:
                return FileResult(Status.PENDING)
            ensure_source_unchanged()
            progress("OCR gata", 0.70)
            progress("aranjez textul", 0.74)

            if paged is not None and not self.exclude_header_footer:
                annotated_text, annotated_paragraphs = _annotate_repeated_header_footer(
                    paged,
                    remove=self.remove_detected_header_footer,
                    join_hyphenated_line_breaks=self.join_hyphenated_line_breaks,
                )
                if annotated_paragraphs is not None:
                    text = annotated_text
                    if paragraphs is not None:
                        paragraphs = annotated_paragraphs

            # Merge OCR lines into paragraphs for non-structured output.
            # Structured output (DOCX level 2+) already merges via
            # _paged_layout_to_docx_paragraphs.
            if paragraphs is None:
                text = _merge_ocr_text_for_output(
                    text,
                    join_hyphenated_line_breaks=self.join_hyphenated_line_breaks,
                )

            text, paragraphs = _apply_line_end_hyphenation_option(
                text,
                paragraphs,
                enabled=self.join_hyphenated_line_breaks,
            )
            text, paragraphs = _apply_ocr_layout_cleanup(text, paragraphs)

            trimmed = text.strip()
            if not trimmed and paged is not None and paged.pages and all(page.skipped_blank for page in paged.pages):
                if txt_requested:
                    txt_dest.write_text("", encoding="utf-8")
                if html_requested:
                    html_writer.write_html("", html_dest, title=Path(source_path).name)
                if md_requested:
                    md_json_writer.write_markdown("", md_dest, title=Path(source_path).name)
                if json_requested:
                    md_json_writer.write_structured_json(
                        "", json_dest, source_path=source_path, engine=self.engine_name, languages=self.ocr_languages,
                    )
                progress("fără text", 1.0)
                return FileResult(Status.EMPTY)

            if self.restore_diacritics:
                progress("restaurez diacritice", 0.78)
                if paragraphs is not None:
                    paragraphs = [
                        (_transform_preserving_markdown_tables(t, restore_romanian_diacritics), h)
                        for t, h in paragraphs
                    ]
                    text = "\n\n".join(t for t, _ in paragraphs if str(t).strip())
                else:
                    text = _transform_preserving_markdown_tables(text, restore_romanian_diacritics)
                if paged is not None:
                    _synchronize_restored_paragraphs(paged, text)
                    paged.text = text

            if corrector and corrector.available:
                progress("corectez text", 0.80)
                if paragraphs is not None:
                    paragraphs = [
                        (_transform_preserving_markdown_tables(t, corrector.correct_text), h)
                        for t, h in paragraphs
                    ]
                    text = "\n\n".join(t for t, _ in paragraphs if str(t).strip())
                else:
                    text = _transform_preserving_markdown_tables(text, corrector.correct_text)
                text, paragraphs = _apply_ocr_layout_cleanup(text, paragraphs)

            if paged is not None:
                for page in paged.pages:
                    changed = False
                    for para in page.paragraphs or []:
                        if not isinstance(para, dict):
                            continue
                        original_text = str(para.get("text") or "")
                        clean_text = original_text
                        if self.join_hyphenated_line_breaks:
                            clean_text = _join_line_end_hyphenation(clean_text)
                        clean_text = _clean_ocr_layout_artifacts(clean_text)
                        if corrector and corrector.available:
                            clean_text = _transform_preserving_markdown_tables(clean_text, corrector.correct_text)
                            clean_text = _clean_ocr_layout_artifacts(clean_text)
                        para["text"] = clean_text
                        changed = changed or clean_text != original_text
                    if changed:
                        # A correction can join or split tokens. Keeping the old
                        # word layer would reintroduce the uncorrected text.
                        page.words = []
                paged.text = text

            manual_boxes: dict[str, list[dict]] = {}
            manual_labels: dict[str, str] = {}
            pdf_redaction_plan: dict[int, list[list[float]]] | None = None
            if self.anonymize_options["enabled"]:
                progress("anonimizez", 0.84)
                # Apply manual box labels from .anonboxes.json
                manual_boxes = _load_manual_anon_boxes(source_path)
                manual_labels = _manual_anon_labels(manual_boxes)
                if paged is not None:
                    for label, replacement in manual_redaction_labels(paged, manual_boxes).items():
                        manual_labels.setdefault(label, replacement)
                if pdf_requested and paged is not None:
                    pdf_redaction_plan = searchable_pdf.build_visual_redaction_plan(
                        paged,
                        self.anonymize_options,
                        manual_boxes,
                    )
                text = anonymize_text(
                    _apply_manual_labels(text, manual_labels),
                    self.anonymize_options,
                )
                if paragraphs is not None:
                    paragraphs = [
                        (
                            anonymize_text(
                                _apply_manual_labels(t, manual_labels),
                                self.anonymize_options,
                            ),
                            h,
                        )
                        for t, h in paragraphs
                    ]
                if paged is not None:
                    paged = anonymize_paged_result(
                        paged, self.anonymize_options, manual_labels, manual_boxes,
                    )

            # ── Scriere output-uri ──
            if self.cancelled:
                return FileResult(Status.PENDING)
            ensure_source_unchanged()
            progress("scriu output", 0.88)
            if txt_requested:
                txt_dest.write_text(text, encoding="utf-8")

            if docx_requested:
                native_layout_written = False
                if self.docx_format_level == docx_writer.LEVEL_HIGH_FI:
                    if self.anonymize_options["enabled"] or self.exclude_header_footer or self.remove_detected_header_footer or manual_preprocess:
                        docx_warning = "DOCX: pentru anonimizare sau excluderea zonelor am folosit formatul sigur, cu textul procesat."
                    elif not docx_writer.has_text_layer(working_pdf):
                        docx_warning = "DOCX: sursa nu este un PDF nativ; am folosit formatul sigur."
                    else:
                        native_layout_written = docx_writer.write_high_fidelity(
                            working_pdf, docx_dest, expected_text=text,
                        )
                        if not native_layout_written:
                            docx_warning = "DOCX: layout-ul nativ nu a păstrat exact textul procesat sau conversia a eșuat; am folosit formatul sigur."
                if not native_layout_written:
                    fallback_warning = self._write_docx_at_level(text, paragraphs, docx_dest)
                    docx_warning = docx_warning or fallback_warning

            if html_requested:
                html_writer.write_html(text, html_dest, title=Path(source_path).name)

            if md_requested:
                md_json_writer.write_markdown(text, md_dest, title=Path(source_path).name, paged=paged)

            if json_requested:
                md_json_writer.write_structured_json(
                    text,
                    json_dest,
                    source_path=source_path,
                    engine=self.engine_name,
                    languages=self.ocr_languages,
                    paged=paged,
                )

            if pdf_requested:
                if pdf_skip_existing_text:
                    searchable_pdf.copy_pdf_output(
                        working_pdf,
                        pdf_dest,
                        pdf_mode=self.pdf_output_mode,
                        optimize=self.pdf_optimize,
                    )
                else:
                    if paged is None:
                        progress("generez PDF căutabil", 0.90)
                        paged = engine.process_pdf_paged(working_pdf, page_map=page_map)
                        for page in paged.pages:
                            page.rotation_applied = int((rotations or {}).get(page.original_page, 0)) % 360
                        _apply_column_reading_order(paged, _load_manual_column_regions(source_path))
                        _apply_layout_template_to_paged_result(paged, self.layout_template)
                        if self.anonymize_options["enabled"]:
                            for label, replacement in manual_redaction_labels(paged, manual_boxes).items():
                                manual_labels.setdefault(label, replacement)
                            pdf_redaction_plan = searchable_pdf.build_visual_redaction_plan(
                                paged,
                                self.anonymize_options,
                                manual_boxes,
                            )
                            paged = anonymize_paged_result(
                                paged, self.anonymize_options, manual_labels, manual_boxes,
                            )
                    pdf_result = searchable_pdf.write_searchable_pdf(
                        working_pdf,
                        pdf_dest,
                        paged,
                        int(getattr(engine, "dpi", 300)),
                        pdf_mode=self.pdf_output_mode,
                        text_policy=self.pdf_text_policy,
                        optimize=self.pdf_optimize,
                        visual_redaction=self.anonymize_options["enabled"],
                        redaction_regions=pdf_redaction_plan,
                    )
                    pdf_warning = str(pdf_result.get("warning") or "") if isinstance(pdf_result, dict) else ""

            # Sidecar JSON for post-OCR preview.
            # Când OCR-ul a fost rulat în mod „structured" (pentru DOCX nivel 2+),
            # nu avem `paged` — rulăm o a doua trecere pe același working_pdf ca
            # să avem datele necesare pentru preview. Penalty-ul e același ca
            # la o pagină de OCR extra, acceptabil vs user-ul fără preview.
            if paged is None and _engine_has_native_paged_ocr(engine):
                try:
                    progress("salvez preview", 0.94)
                    paged = engine.process_pdf_paged(working_pdf, page_map=page_map)
                    for page in paged.pages:
                        page.rotation_applied = int((rotations or {}).get(page.original_page, 0)) % 360
                    _apply_column_reading_order(paged, _load_manual_column_regions(source_path))
                    _apply_layout_template_to_paged_result(paged, self.layout_template)
                    if self.anonymize_options["enabled"]:
                        paged = anonymize_paged_result(
                            paged, self.anonymize_options, manual_labels, manual_boxes,
                        )
                except Exception as e:
                    _log_error(f"sidecar paged re-run for {source_path}", e)
                    paged = None

            if paged is not None and paged.pages:
                try:
                    from .sidecar import read_sidecar, write_sidecar
                    payload = paged.to_json(
                        engine=self.engine_name,
                        source_path=source_path,
                        dpi=int(getattr(engine, "dpi", 300)),
                    )
                    payload["full_text"] = text
                    payload["languages"] = self.ocr_languages
                    if source_signature is not None:
                        payload["source_signature"] = source_signature
                    payload["export_settings"] = {
                        "formats": list(self.output_formats),
                        "docx": {"level": self.docx_format_level},
                        "pdf": {
                            "mode": self.pdf_output_mode,
                            "text_policy": self.pdf_text_policy,
                            "optimize": self.pdf_optimize,
                            "visual_redaction": self.anonymize_options["enabled"],
                        },
                    }
                    payload["source_transform"] = {
                        "included_pages": page_map,
                        "rotations": dict(rotations or {}),
                    }
                    if pdf_redaction_plan is not None:
                        payload["pdf_redaction_regions"] = pdf_redaction_plan
                    # Sidecars may hold manual corrections; completing a
                    # missing export format must honor no-overwrite for these too.
                    if self.overwrite or read_sidecar(pdf.dest_base) is None:
                        write_sidecar(pdf.dest_base, payload)
                        print(f"[sidecar] saved preview for {pdf.dest_base} ({len(paged.pages)} pagini)")
                except Exception as e:
                    _log_error(f"sidecar write for {pdf.path}", e)
            else:
                print(f"[sidecar] SKIP {pdf.dest_base} — fără pagini OCR-izate")

            line_count = text.count("\n") + 1 if text.strip() else 0
            progress("finalizez", 1.0)
            return FileResult(Status.COMPLETED, lines=line_count, error="\n".join(message for message in (docx_warning, pdf_warning) if message))

        except Exception as e:
            msg = _log_error(f"engine={self.engine_name} pdf={source_path}", e)
            progress("eroare", 1.0)
            return FileResult(Status.FAILED, error=msg)

    def _write_docx_at_level(
        self,
        text: str,
        paragraphs: list[tuple[str, float]] | None,
        dest: Path,
    ) -> str:
        """Alege writer-ul DOCX potrivit pentru `self.docx_format_level`."""
        lvl = self.docx_format_level
        def _safe_fallback() -> None:
            if lvl >= docx_writer.LEVEL_SIZES:
                docx_writer.write_with_headings(text, dest)
            else:
                docx_writer.write_with_lists(text, dest)
            if not docx_writer.docx_matches_text(dest, text):
                docx_writer.write_plain(text, dest)

        try:
            structured_ok = (
                paragraphs is not None
                and docx_writer.structured_paragraphs_match_text(paragraphs, text)
            )
            if lvl == docx_writer.LEVEL_PLAIN:
                docx_writer.write_plain(text, dest)
            elif lvl == docx_writer.LEVEL_LISTS:
                docx_writer.write_with_lists(text, dest)
            elif lvl == docx_writer.LEVEL_SIZES and structured_ok:
                docx_writer.write_with_sizes(paragraphs, dest)
            elif lvl == docx_writer.LEVEL_SIZES:
                docx_writer.write_with_headings(text, dest)
            elif lvl == docx_writer.LEVEL_HIGH_FI:
                docx_writer.write_plain(text, dest)
            else:
                docx_writer.write_with_lists(text, dest)
        except Exception:
            _safe_fallback()
            return "DOCX: formatarea selectată a eșuat; am folosit o formatare sigură."

        if not docx_writer.docx_matches_text(dest, text):
            _safe_fallback()
            return "DOCX: formatarea selectată modifica textul; am folosit o formatare sigură."
        return ""

    def _dest_paths_for(self, pdf: PDFFile) -> list[Path]:
        paths: list[Path] = []
        for fmt in self.output_formats:
            if fmt == "pdf":
                paths.append(searchable_pdf.output_path_for(pdf.dest_base))
            elif fmt == "json":
                paths.append(md_json_writer.json_output_path_for(pdf.dest_base))
            else:
                paths.append(pdf.dest_base.with_name(pdf.dest_base.name + f".{fmt}"))
        return paths

    # ------------------------------------------------------------------
    # Descoperire PDF-uri (recursiv, din TOATE folderele sursă)
    # ------------------------------------------------------------------

    def _discover_pdfs(self) -> list[PDFFile]:
        files = discover_files(
            [str(d) for d in self.source_dirs],
            str(self.dest_dir) if self.dest_dir else None,
            self.input_kinds,
        )
        if self.file_selection is not None:
            files = [f for f in files if str(f.path) in self.file_selection]
        return files
