"""Searchable PDF writer.

Creates a PDF that preserves the visual source page and adds an invisible OCR
text layer. Bounding boxes are expected in the same pixel coordinate system as
the PagedOCRResult page metadata.
"""

from __future__ import annotations

import io
import os
import re
import shutil
import subprocess
import tempfile
import sys
import math
from functools import lru_cache
from pathlib import Path

import fitz  # PyMuPDF

from .anonymizer import find_sensitive_spans
from .ocr_engines import IMAGE_EXTENSIONS, PDF_EXTENSIONS, PagedOCRResult


SEARCHABLE_PDF_SUFFIX = ".searchable.pdf"
PDF_MODE_SEARCHABLE = "searchable"
PDF_MODE_PDFA = "pdfa"
PDF_TEXT_POLICY_OCR = "ocr"
PDF_TEXT_POLICY_SKIP_TEXT = "skip_text"
PDF_TEXT_POLICY_FORCE_OCR = "force_ocr"
PDF_TEXT_POLICY_REDO_OCR = "redo_ocr"
PDF_OPTIMIZE_NONE = "none"
PDF_OPTIMIZE_STANDARD = "standard"
PDF_OPTIMIZE_STRONG = "strong"


class VisualRedactionError(RuntimeError):
    """Raised when sensitive OCR text cannot be mapped to a visual region."""


def output_path_for(dest_base: Path) -> Path:
    return dest_base.with_name(dest_base.name + SEARCHABLE_PDF_SUFFIX)


def _rect_from_bbox(bbox: list[float], x_scale: float, y_scale: float) -> fitz.Rect:
    x, y, w, h = [float(v) for v in bbox]
    return fitz.Rect(
        x * x_scale,
        y * y_scale,
        (x + w) * x_scale,
        (y + h) * y_scale,
    )


def _bbox_union(items: list[list[float]]) -> list[float] | None:
    valid = []
    for bbox in items:
        if not isinstance(bbox, (list, tuple)) or len(bbox) < 4:
            continue
        try:
            x, y, w, h = [float(v) for v in bbox[:4]]
        except (TypeError, ValueError):
            continue
        if w > 0 and h > 0:
            valid.append((x, y, w, h))
    if not valid:
        return None
    x0 = min(item[0] for item in valid)
    y0 = min(item[1] for item in valid)
    x1 = max(item[0] + item[2] for item in valid)
    y1 = max(item[1] + item[3] for item in valid)
    return [x0, y0, x1 - x0, y1 - y0]


def _manual_label_spans(text: str, labels: set[str]) -> list[tuple[int, int]]:
    spans: list[tuple[int, int]] = []
    for label in labels:
        if not label:
            continue
        for match in re.finditer(re.escape(label), text, flags=re.IGNORECASE):
            spans.append(match.span())
    return spans


def _merge_char_spans(spans: list[tuple[int, int]]) -> list[tuple[int, int]]:
    merged: list[tuple[int, int]] = []
    for start, end in sorted(spans):
        if end <= start:
            continue
        if not merged or start > merged[-1][1]:
            merged.append((start, end))
        else:
            merged[-1] = (merged[-1][0], max(merged[-1][1], end))
    return merged


def _all_sensitive_spans(text: str, options: dict, manual_labels: set[str]) -> list[tuple[int, int]]:
    return _merge_char_spans(
        find_sensitive_spans(text, options) + _manual_label_spans(text, manual_labels)
    )


def _manual_boxes_for_page(manual_boxes: dict | None, page_ocr) -> list[dict]:
    from .anonymizer import _manual_boxes_for_page as lookup
    return lookup(manual_boxes, page_ocr)


def build_visual_redaction_plan(
    paged: PagedOCRResult,
    anonymize_options: dict,
    manual_boxes: dict | None = None,
) -> dict[int, list[list[float]]]:
    """Map automatic/manual PII detections to per-page OCR pixel rectangles.

    Word boxes are used where available. Engines that expose only paragraph
    geometry redact the whole affected paragraph. Any detected sensitive text
    without usable geometry aborts the export instead of producing a leak.
    """
    if paged is None or not getattr(paged, "pages", None):
        raise VisualRedactionError("Anonimizarea PDF necesită coordonate OCR pe pagini")
    if any(getattr(page, "geometry_transformed", False) and not getattr(page, "geometry_mapped", False) for page in paged.pages):
        raise VisualRedactionError(
            "Redactarea vizuală nu poate folosi coordonate modificate prin decupare, "
            "rotire automată sau deskew. Dezactivați aceste opțiuni și reluați OCR."
        )

    manual_source = manual_boxes if isinstance(manual_boxes, dict) else {}
    manual_labels = {
        str(box.get("label") or "").strip()
        for page_boxes in manual_source.values()
        if isinstance(page_boxes, list)
        for box in page_boxes
        if isinstance(box, dict) and str(box.get("label") or "").strip()
    }
    plan: dict[int, list[list[float]]] = {}
    unmapped: list[str] = []
    page_sensitive_text_found = False

    for page_ocr in paged.pages:
        page_number = int(getattr(page_ocr, "page", 0) or 0)
        if page_number <= 0:
            continue
        width = max(0, int(getattr(page_ocr, "width_px", 0) or 0))
        height = max(0, int(getattr(page_ocr, "height_px", 0) or 0))
        if width <= 0 or height <= 0:
            unmapped.append(f"pagina {page_number}: dimensiuni OCR invalide")
            continue

        page_rects: list[list[float]] = []
        group_sensitive: set[str] = set()
        groups: dict[str, list[dict]] = {}
        for index, word in enumerate(getattr(page_ocr, "words", []) or []):
            if not isinstance(word, dict) or not str(word.get("text") or "").strip():
                continue
            key = str(word.get("para_id") or "__page__")
            groups.setdefault(key, []).append({**word, "_order": index})

        for key, words in groups.items():
            if key == "__page__":
                words.sort(key=lambda item: (
                    float((item.get("bbox") or [0, 0])[1]),
                    float((item.get("bbox") or [0, 0])[0]),
                    item["_order"],
                ))
            parts: list[str] = []
            ranges: list[tuple[int, int, dict]] = []
            cursor = 0
            for word in words:
                token = str(word.get("text") or "").strip()
                if not token:
                    continue
                if parts:
                    cursor += 1
                start = cursor
                parts.append(token)
                cursor += len(token)
                ranges.append((start, cursor, word))
            group_text = " ".join(parts)
            spans = _all_sensitive_spans(group_text, anonymize_options, manual_labels)
            if not spans:
                continue
            page_sensitive_text_found = True
            group_sensitive.add(key)
            for start, end in spans:
                matched_words = [
                    word
                    for word_start, word_end, word in ranges
                    if word_start < end and word_end > start
                ]
                boxes = [word.get("bbox") for word in matched_words]
                valid_boxes = [
                    box for box in boxes
                    if isinstance(box, (list, tuple))
                    and len(box) >= 4
                    and _bbox_union([box]) is not None
                ]
                if len(valid_boxes) != len(matched_words):
                    unmapped.append(f"pagina {page_number}: text sensibil cu bbox incomplet")
                    continue
                bbox = _bbox_union(boxes)
                if bbox:
                    page_rects.append(bbox)
                else:
                    unmapped.append(f"pagina {page_number}: text sensibil fără bbox de cuvânt")

        paragraphs = [
            item for item in (getattr(page_ocr, "paragraphs", []) or [])
            if isinstance(item, dict)
        ]
        for paragraph in paragraphs:
            paragraph_text = str(paragraph.get("text") or "")
            spans = _all_sensitive_spans(paragraph_text, anonymize_options, manual_labels)
            if not spans:
                continue
            page_sensitive_text_found = True
            paragraph_id = str(paragraph.get("id") or "")
            if paragraph_id and paragraph_id in group_sensitive:
                continue
            bbox = _bbox_union([paragraph.get("bbox")])
            if bbox:
                # Engines such as Docling / Surya expose line or paragraph
                # boxes only; redacting the whole box is conservative but safe.
                page_rects.append(bbox)
            else:
                unmapped.append(f"pagina {page_number}: paragraf sensibil fără bbox")

        for box in _manual_boxes_for_page(manual_source, page_ocr):
            try:
                x = max(0.0, min(100.0, float(box.get("x", 0))))
                y = max(0.0, min(100.0, float(box.get("y", 0))))
                w = max(0.0, min(100.0 - x, float(box.get("w", 0))))
                h = max(0.0, min(100.0 - y, float(box.get("h", 0))))
            except (TypeError, ValueError):
                continue
            if w > 0 and h > 0:
                page_rects.append([width * x / 100.0, height * y / 100.0, width * w / 100.0, height * h / 100.0])

        page_text = "\n".join(str(item.get("text") or "") for item in paragraphs)
        if not page_text and groups:
            page_text = "\n".join(" ".join(str(word.get("text") or "") for word in words) for words in groups.values())
        page_spans = _all_sensitive_spans(page_text, anonymize_options, manual_labels)
        if page_spans:
            page_sensitive_text_found = True
        if page_spans and not page_rects:
            unmapped.append(f"pagina {page_number}: text sensibil nemapat")

        if page_rects:
            plan[page_number] = page_rects

    if (
        _all_sensitive_spans(str(getattr(paged, "text", "") or ""), anonymize_options, manual_labels)
        and not page_sensitive_text_found
    ):
        unmapped.append("textul OCR global conține date sensibile fără pagină mapată")
    if unmapped:
        raise VisualRedactionError("; ".join(unmapped[:5]))
    return plan


def _apply_visual_redactions(
    doc: fitz.Document,
    paged: PagedOCRResult,
    redaction_regions: dict[int, list[list[float]]],
) -> int:
    count = 0
    for page_ocr in paged.pages:
        page_index = int(getattr(page_ocr, "page", 0) or 0) - 1
        if page_index < 0 or page_index >= doc.page_count:
            continue
        page = doc[page_index]
        if page_ocr.width_px <= 0 or page_ocr.height_px <= 0:
            continue
        x_scale = page.rect.width / float(page_ocr.width_px)
        y_scale = page.rect.height / float(page_ocr.height_px)
        page_count = 0
        for bbox in redaction_regions.get(page_index + 1, []):
            rect = _rect_from_bbox(bbox, x_scale, y_scale)
            margin = max(1.0, min(4.0, rect.height * 0.12))
            rect = fitz.Rect(rect.x0 - margin, rect.y0 - margin, rect.x1 + margin, rect.y1 + margin) & page.rect
            if rect.is_empty or rect.width <= 0 or rect.height <= 0:
                continue
            page.add_redact_annot(rect, fill=(0, 0, 0), cross_out=False)
            count += 1
            page_count += 1
        if page_count:
            # PyMuPDF 1.23 (versiunea minimă acceptată de proiect) nu expune
            # pe toate patch-urile aceiași parametri / aceleași constante.
            # Cerem cea mai strictă redactare disponibilă, apoi revenim la
            # semnătura veche dacă runtime-ul nu cunoaște opțiunile noi.
            image_mode = getattr(fitz, "PDF_REDACT_IMAGE_PIXELS", 2)
            redact_options = {"images": image_mode}
            graphics_mode = getattr(fitz, "PDF_REDACT_LINE_ART_REMOVE_IF_TOUCHED", None)
            text_mode = getattr(fitz, "PDF_REDACT_TEXT_REMOVE", None)
            if graphics_mode is not None:
                redact_options["graphics"] = graphics_mode
            if text_mode is not None:
                redact_options["text"] = text_mode
            try:
                page.apply_redactions(**redact_options)
            except TypeError:
                page.apply_redactions(images=image_mode)
    return count


def _font_size_for(rect: fitz.Rect) -> float:
    # Keep the invisible text inside the bbox. The exact visual size is not
    # visible, but it matters for selection/search geometry.
    return max(4.0, min(72.0, rect.height * 0.82))


@lru_cache(maxsize=1)
def _ocr_fonts():
    root = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent))
    font_path = root / "fonts" / "NotoSans-Regular.ttf"
    return fitz.Font(fontfile=str(font_path)), fitz.Font("cjk")


def _insert_invisible_textbox(page: fitz.Page, rect: fitz.Rect, text: str, quad=None) -> None:
    text = " ".join(str(text or "").split())
    if not text or rect.is_empty or rect.width <= 0 or rect.height <= 0:
        return
    points = [fitz.Point(point) for point in (quad or [rect.tl, rect.tr, rect.br, rect.bl])]
    if len(points) != 4 or not all(math.isfinite(v) for point in points for v in point):
        raise ValueError("Geometrie OCR invalidă pentru stratul PDF")
    # OCR coordinates follow the rendered page; insertions use unrotated PDF
    # coordinates even when the source has a /Rotate entry.
    tl, tr, br, bl = [point * page.derotation_matrix for point in points]
    fonts = _ocr_fonts()
    runs = []
    for char in text:
        choice = next((i for i, font in enumerate(fonts) if font.has_glyph(ord(char))), None)
        if choice is None:
            raise ValueError(f"Caracterul U+{ord(char):04X} nu are font disponibil pentru PDF")
        if runs and runs[-1][0] == choice:
            runs[-1][1] += char
        else:
            runs.append([choice, char])
    used = {choice for choice, _ in runs}
    ascent = max(fonts[i].ascender for i in used)
    descent = min(fonts[i].descender for i in used)
    height = ascent - descent
    width = sum(fonts[i].text_length(value, fontsize=1) for i, value in runs)
    if width <= 0 or height <= 0:
        return
    right, down = (tr - tl) / width, (bl - tl) / height
    # Morph's linear part uses PDF y-up coordinates; the page points use y-down.
    matrix = fitz.Matrix(right.x, -right.y, -down.x, down.y, 0, 0)
    advance = 0.0
    for choice, value in runs:
        font = fonts[choice]
        name = f"BatchOCRUnicode{choice}"
        page.insert_font(fontname=name, fontbuffer=font.buffer)
        origin = tl + down * ascent + right * advance
        page.insert_text(origin, value, fontsize=1, fontname=name,
                         morph=(origin, matrix), render_mode=3, overlay=True)
        advance += font.text_length(value, fontsize=1)


def pdf_has_text_layer(path: str, min_total_chars: int = 50) -> bool:
    if Path(path).suffix.lower() not in PDF_EXTENSIONS:
        return False
    try:
        with fitz.open(path) as doc:
            total = 0
            for page in doc:
                total += len((page.get_text("text") or "").strip())
                if total >= min_total_chars:
                    return True
    except Exception:
        return False
    return False


def _source_to_pdf(
    source_path: str,
    fallback_dpi: int,
    rasterize_pdf: bool = False,
) -> fitz.Document:
    ext = Path(source_path).suffix.lower()
    if ext in PDF_EXTENSIONS and not rasterize_pdf:
        return fitz.open(source_path)

    if ext in PDF_EXTENSIONS:
        src_pdf = fitz.open(source_path)
        out = fitz.open()
        try:
            scale = fallback_dpi / 72.0
            mat = fitz.Matrix(scale, scale)
            for page in src_pdf:
                pix = page.get_pixmap(matrix=mat, alpha=False)
                new_page = out.new_page(width=page.rect.width, height=page.rect.height)
                new_page.insert_image(new_page.rect, stream=pix.tobytes("png"))
        except Exception:
            out.close()
            raise
        finally:
            src_pdf.close()
        return out

    if ext not in IMAGE_EXTENSIONS:
        raise ValueError(f"Format neacceptat pentru PDF căutabil: {ext}")

    from PIL import Image, ImageOps

    src = fitz.open()
    try:
        with Image.open(source_path) as img:
            for frame in range(getattr(img, "n_frames", 1)):
                img.seek(frame)
                cur = ImageOps.exif_transpose(img.copy())
                if cur.mode not in ("RGB", "RGBA"):
                    cur = cur.convert("RGB")
                try:
                    width_pt = cur.width * 72.0 / max(1, fallback_dpi)
                    height_pt = cur.height * 72.0 / max(1, fallback_dpi)
                    page = src.new_page(width=width_pt, height=height_pt)
                    buf = io.BytesIO()
                    cur.save(buf, format="PNG")
                    page.insert_image(page.rect, stream=buf.getvalue())
                finally:
                    cur.close()
    except Exception:
        src.close()
        raise
    return src


def _save_pdf(doc: fitz.Document, dest: Path, optimize: str) -> None:
    opt = (optimize or PDF_OPTIMIZE_STANDARD).lower()
    params = {
        "garbage": 4,
        "deflate": True,
        "clean": False,
    }
    if opt == PDF_OPTIMIZE_NONE:
        params = {"garbage": 2, "deflate": False, "clean": False}
    elif opt == PDF_OPTIMIZE_STRONG:
        params.update({
            "clean": True,
            "deflate_images": True,
            "deflate_fonts": True,
            "use_objstms": 1,
            "compression_effort": 9,
        })
    dest.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=dest.stem + ".", suffix=".pdf", dir=dest.parent)
    os.close(fd)
    try:
        doc.save(tmp_name, **params)
        os.replace(tmp_name, dest)
    finally:
        Path(tmp_name).unlink(missing_ok=True)


def _find_ghostscript() -> str | None:
    candidates = [
        "gswin64c",
        "gswin32c",
        "gs",
    ]
    for name in candidates:
        found = shutil.which(name)
        if found:
            return found
    win_roots = [
        Path(os.environ.get("ProgramFiles", r"C:\Program Files")) / "gs",
        Path(os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)")) / "gs",
    ]
    for root in win_roots:
        if not root.exists():
            continue
        for exe in sorted(root.glob(r"gs*\bin\gswin64c.exe"), reverse=True):
            return str(exe)
        for exe in sorted(root.glob(r"gs*\bin\gswin32c.exe"), reverse=True):
            return str(exe)
    return None


def _convert_to_pdfa(src: Path, dest: Path) -> tuple[bool, str]:
    gs = _find_ghostscript()
    if not gs:
        return False, "Ghostscript nu este instalat"
    cmd = [
        gs,
        "-dPDFA=2",
        "-dBATCH",
        "-dNOPAUSE",
        "-dNOOUTERSAVE",
        "-dUseCIEColor",
        "-sProcessColorModel=DeviceRGB",
        "-sDEVICE=pdfwrite",
        "-dPDFACompatibilityPolicy=1",
        f"-sOutputFile={str(dest)}",
        str(src),
    ]
    try:
        startupinfo = None
        if os.name == "nt":
            startupinfo = subprocess.STARTUPINFO()
            startupinfo.dwFlags |= subprocess.STARTF_USESHOWWINDOW
        proc = subprocess.run(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            startupinfo=startupinfo,
            timeout=300,
        )
    except Exception as e:
        return False, str(e)
    if proc.returncode != 0:
        return False, (proc.stderr or proc.stdout or "").strip()
    if not dest.is_file() or dest.stat().st_size == 0:
        return False, "Ghostscript nu a produs un fișier PDF/A"
    return True, ""


def _finalize_pdf(doc: fitz.Document, dest: Path, pdf_mode: str, optimize: str) -> dict:
    mode = (pdf_mode or PDF_MODE_SEARCHABLE).lower()
    dest.parent.mkdir(parents=True, exist_ok=True)
    if mode != PDF_MODE_PDFA:
        _save_pdf(doc, dest, optimize)
        return {"ok": True, "pdfa": False}

    fd, tmp_name = tempfile.mkstemp(suffix=".pdf")
    os.close(fd)
    tmp = Path(tmp_name)
    fd, converted_name = tempfile.mkstemp(prefix=dest.stem + ".", suffix=".pdf", dir=dest.parent)
    os.close(fd)
    converted = Path(converted_name)
    try:
        _save_pdf(doc, tmp, optimize)
        ok, error = _convert_to_pdfa(tmp, converted)
        if ok:
            os.replace(converted, dest)
            return {"ok": True, "pdfa": True}
        raise RuntimeError(f"Conversia PDF/A a eșuat: {error}")
    finally:
        try:
            tmp.unlink()
        except OSError:
            pass
        converted.unlink(missing_ok=True)


def write_searchable_pdf(
    source_path: str,
    dest: Path,
    paged: PagedOCRResult,
    dpi: int,
    pdf_mode: str = PDF_MODE_SEARCHABLE,
    text_policy: str = PDF_TEXT_POLICY_OCR,
    optimize: str = PDF_OPTIMIZE_STANDARD,
    visual_redaction: bool = False,
    redaction_regions: dict[int, list[list[float]]] | None = None,
) -> dict:
    """Write a searchable PDF with invisible OCR text.

    The visual layer comes from `source_path`, which may be the original PDF,
    a temporary page-selected/rotated PDF, or an image file. The text layer is
    built from word boxes when available and falls back to paragraph boxes.
    """
    if not paged.pages:
        raise ValueError("Nu există date OCR paged pentru PDF căutabil")
    transformed = any(getattr(page, "geometry_transformed", False) and not getattr(page, "geometry_mapped", False) for page in paged.pages)
    if visual_redaction and transformed:
        raise VisualRedactionError(
            "Redactarea vizuală nu poate folosi coordonate modificate prin decupare, "
            "rotire automată sau deskew. Dezactivați aceste opțiuni și reluați OCR."
        )

    rasterize_pdf = visual_redaction or (text_policy or "").lower() in {
        PDF_TEXT_POLICY_FORCE_OCR,
        PDF_TEXT_POLICY_REDO_OCR,
    }
    doc = _source_to_pdf(source_path, dpi, rasterize_pdf=rasterize_pdf)
    try:
        redaction_count = 0
        if visual_redaction:
            if redaction_regions is None:
                raise VisualRedactionError("Planul de redactare vizuală lipsește")
            redaction_count = _apply_visual_redactions(doc, paged, redaction_regions)

        for page_ocr in paged.pages:
            page_index = page_ocr.page - 1
            if page_index < 0 or page_index >= doc.page_count:
                continue
            page = doc[page_index]
            if page_ocr.width_px <= 0 or page_ocr.height_px <= 0:
                continue
            x_scale = page.rect.width / float(page_ocr.width_px)
            y_scale = page.rect.height / float(page_ocr.height_px)

            items = page_ocr.words if page_ocr.words else page_ocr.paragraphs
            for item in items:
                bbox = item.get("bbox") if isinstance(item, dict) else None
                text = item.get("text", "") if isinstance(item, dict) else ""
                if not bbox:
                    continue
                rect = _rect_from_bbox(bbox, x_scale, y_scale)
                raw_quad = item.get("bbox_quad")
                quad = [[float(x) * x_scale, float(y) * y_scale] for x, y in raw_quad] if raw_quad else None
                _insert_invisible_textbox(page, rect, text, quad=quad)

        # Auto-bookmarks (TOC) din titlurile detectate de OCR
        bookmarks_added = 0
        try:
            from .md_json_writer import extract_headings_for_toc
            toc = extract_headings_for_toc(paged)
            if toc:
                doc.set_toc(toc)
                bookmarks_added = len(toc)
        except Exception:
            bookmarks_added = 0

        result = _finalize_pdf(doc, dest, pdf_mode, optimize)
        if transformed:
            result["warning"] = (
                "Poziția textului PDF poate fi imprecisă după decupare, rotire automată sau deskew."
            )
        result["bookmarks"] = bookmarks_added
        if visual_redaction:
            result.update({
                "visual_redaction": True,
                "redaction_count": redaction_count,
                "rasterized": True,
            })
        return result
    finally:
        doc.close()


def copy_pdf_output(
    source_path: str,
    dest: Path,
    pdf_mode: str = PDF_MODE_SEARCHABLE,
    optimize: str = PDF_OPTIMIZE_STANDARD,
) -> dict:
    if Path(source_path).suffix.lower() not in PDF_EXTENSIONS:
        raise ValueError("Skip text policy is available only for PDF sources")
    doc = fitz.open(source_path)
    try:
        return _finalize_pdf(doc, dest, pdf_mode, optimize)
    finally:
        doc.close()
