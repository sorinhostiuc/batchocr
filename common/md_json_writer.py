"""Markdown (.md), structured JSON (.structured.json), and PDF TOC bookmark helpers."""
from __future__ import annotations

import json
import re
from datetime import datetime
from pathlib import Path

_HEADING_PREFIX_RE = re.compile(
    r"^(?:CAPITOLUL|CAP\.|SEC[TȚ]IUNEA|TITLUL|ARTICOLUL|ART\.|ANEXA|PARTEA)\b",
    re.IGNORECASE,
)
_TABLE_LINE_RE = re.compile(r"^\s*\|.+\|\s*$")


def json_output_path_for(dest_base: Path) -> Path:
    """Return non-colliding structured JSON output path (preview sidecar uses `.json`)."""
    dest_base = Path(dest_base)
    return dest_base.with_name(dest_base.name + ".structured.json")


def _infer_heading_level(text: str, kind: str = "") -> int:
    """Return 1 or 2 if paragraph looks like a heading, else 0."""
    clean = " ".join(str(text or "").split()).strip()
    if not clean or len(clean) > 120 or "\n" in str(text or "").strip():
        return 0
    if _TABLE_LINE_RE.match(clean):
        return 0
    k = str(kind or "").strip().lower()
    if k in {"title", "heading1", "h1"}:
        return 1
    if k in {"heading", "heading2", "section_header", "section-header", "h2"}:
        return 2
    # Heuristic fallback for engines without explicit semantic heading labels
    if _HEADING_PREFIX_RE.match(clean) and not clean.endswith((",", ";")):
        return 1 if re.match(r"^(?:TITLUL|CAPITOLUL|PARTEA|ANEXA)\b", clean, re.IGNORECASE) else 2
    letters = [c for c in clean if c.isalpha()]
    if (
        len(letters) >= 4
        and len(clean) <= 85
        and all(c.isupper() for c in letters)
        and not clean.endswith((".", ",", ";"))
    ):
        return 1
    return 0


def extract_headings_for_toc(paged) -> list[list]:
    """Build PyMuPDF `set_toc()` entries `[level, title, page_1based]` from PagedOCRResult."""
    if paged is None or not getattr(paged, "pages", None):
        return []
    toc: list[list] = []
    seen: set[tuple[int, str]] = set()
    for page_ocr in paged.pages:
        page_no = int(getattr(page_ocr, "page", 0) or 0)
        if page_no <= 0:
            continue
        for para in getattr(page_ocr, "paragraphs", None) or []:
            if not isinstance(para, dict):
                continue
            raw_text = str(para.get("text") or "").strip()
            if not raw_text:
                continue
            first_line = raw_text.splitlines()[0].strip()
            kind = str(para.get("kind") or "")
            if not kind and isinstance(para.get("format"), dict):
                kind = str(para["format"].get("style") or "")
            level = _infer_heading_level(first_line, kind)
            if level <= 0:
                continue
            title = " ".join(first_line.split())[:100]
            key = (page_no, title.casefold())
            if key in seen:
                continue
            seen.add(key)
            # PyMuPDF requires the very first TOC entry to have level == 1
            if not toc and level > 1:
                level = 1
            toc.append([level, title, page_no])
    return toc


def write_markdown(
    text: str,
    dest: Path,
    *,
    title: str = "",
    paged=None,
) -> Path:
    """Write clean Markdown (.md) with headings, lists, and preserved Markdown tables."""
    dest = Path(dest)
    dest.parent.mkdir(parents=True, exist_ok=True)
    blocks: list[str] = []

    if paged is not None and getattr(paged, "pages", None):
        has_any_para = any(getattr(p, "paragraphs", None) for p in paged.pages)
        if has_any_para:
            for page_ocr in paged.pages:
                if not getattr(page_ocr, "paragraphs", None):
                    words = getattr(page_ocr, "words", None) or []
                    page_text = " ".join(str(w.get("text") or "") for w in words if isinstance(w, dict)).strip()
                    if page_text:
                        blocks.append(page_text)
                    continue
                for para in getattr(page_ocr, "paragraphs", None) or []:
                    if not isinstance(para, dict):
                        continue
                    ptxt = str(para.get("text") or "").strip()
                    if not ptxt:
                        continue
                    kind = str(para.get("kind") or "")
                    if not kind and isinstance(para.get("format"), dict):
                        kind = str(para["format"].get("style") or "")
                    if kind == "table" or _TABLE_LINE_RE.match(ptxt.splitlines()[0]):
                        blocks.append(ptxt)
                        continue
                    lvl = _infer_heading_level(ptxt, kind)
                    if lvl == 1:
                        blocks.append(f"# {ptxt}")
                    elif lvl == 2:
                        blocks.append(f"## {ptxt}")
                    else:
                        blocks.append(ptxt)

    if not blocks:
        for raw_para in re.split(r"\n\s*\n", str(text or "").strip()):
            ptxt = raw_para.strip()
            if not ptxt:
                continue
            if _TABLE_LINE_RE.match(ptxt.splitlines()[0]):
                blocks.append(ptxt)
                continue
            lvl = _infer_heading_level(ptxt)
            if lvl == 1:
                blocks.append(f"# {ptxt}")
            elif lvl == 2:
                blocks.append(f"## {ptxt}")
            else:
                blocks.append(ptxt)

    header = f"<!-- Source: {title} -->\n\n" if title and not blocks else ""
    out = header + "\n\n".join(blocks) + ("\n" if blocks else "")
    dest.write_text(out, encoding="utf-8")
    return dest


def write_structured_json(
    text: str,
    dest: Path,
    *,
    source_path: str = "",
    engine: str = "",
    languages: str = "",
    paged=None,
) -> Path:
    """Write RAG/automation-ready structured JSON (.structured.json)."""
    dest = Path(dest)
    dest.parent.mkdir(parents=True, exist_ok=True)
    pages_payload: list[dict] = []
    if paged is not None and getattr(paged, "pages", None):
        for page_ocr in paged.pages:
            paras_out: list[dict] = []
            for para in getattr(page_ocr, "paragraphs", None) or []:
                if not isinstance(para, dict):
                    continue
                ptxt = str(para.get("text") or "").strip()
                if not ptxt:
                    continue
                kind = str(para.get("kind") or "paragraph")
                lvl = _infer_heading_level(ptxt, kind)
                if kind == "paragraph" and lvl > 0:
                    kind = f"heading{lvl}"
                entry: dict = {
                    "id": str(para.get("id") or ""),
                    "kind": kind,
                    "text": ptxt,
                    "bbox": para.get("bbox") or [],
                }
                if "conf" in para and para["conf"] is not None:
                    entry["confidence"] = para["conf"]
                if para.get("bbox_quad"):
                    entry["bbox_quad"] = para["bbox_quad"]
                if para.get("layout_bbox"):
                    entry["layout_bbox"] = para["layout_bbox"]
                paras_out.append(entry)
            pages_payload.append({
                "page": int(getattr(page_ocr, "page", 0) or 0),
                "original_page": int(getattr(page_ocr, "original_page", 0) or 0),
                "width_px": int(getattr(page_ocr, "width_px", 0) or 0),
                "height_px": int(getattr(page_ocr, "height_px", 0) or 0),
                "rotation_applied": int(getattr(page_ocr, "rotation_applied", 0) or 0),
                "geometry_transformed": bool(getattr(page_ocr, "geometry_transformed", False)),
                "geometry_mapped": bool(getattr(page_ocr, "geometry_mapped", False)),
                "layout_width_px": int(getattr(page_ocr, "layout_width_px", 0) or 0),
                "layout_height_px": int(getattr(page_ocr, "layout_height_px", 0) or 0),
                "source_to_layout": getattr(page_ocr, "source_to_layout", None),
                "paragraphs": paras_out,
                "words": [
                    {key: word[key] for key in ("text", "bbox", "bbox_quad", "layout_bbox", "conf", "para_id", "line_id") if key in word}
                    for word in getattr(page_ocr, "words", None) or []
                    if isinstance(word, dict) and str(word.get("text") or "").strip()
                ],
            })

    payload = {
        "schema": "batchocr.v4.document",
        "exported_at": datetime.now().isoformat(timespec="seconds"),
        "source_file": Path(source_path).name if source_path else "",
        "source_path": str(source_path or ""),
        "engine": str(engine or ""),
        "languages": str(languages or ""),
        "page_count": len(pages_payload) if pages_payload else (1 if str(text or "").strip() else 0),
        "headings": [
            {"level": lvl, "title": ttl, "page": pg}
            for lvl, ttl, pg in extract_headings_for_toc(paged)
        ],
        "full_text": str(text or ""),
        "pages": pages_payload,
    }
    dest.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return dest
