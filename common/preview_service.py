"""PDF/image rendering for the preview panel.

All render functions return base64-encoded PNG data URIs suitable for <img src>.
Rotations are applied at render time (baked into the pixels) so the frontend
doesn't need CSS transforms for orientation.
"""
from __future__ import annotations

import base64
import io
from pathlib import Path
import json

import fitz  # PyMuPDF
from PIL import Image, ImageOps

from .preprocessing import preprocess_for_ocr
from .ocr_engines import IMAGE_EXTENSIONS, PDF_EXTENSIONS
from .geometry import (image_geometry, matrix_for_rotation, compose_matrices,
                       invert_matrix, transform_region, transform_points,
                       transform_normalized_region)


def _pil_to_data_uri(img: Image.Image, fmt: str = "PNG") -> str:
    buf = io.BytesIO()
    img.save(buf, fmt)
    b64 = base64.b64encode(buf.getvalue()).decode("ascii")
    return f"data:image/{fmt.lower()};base64,{b64}"


def get_page_count(path: str) -> int:
    p = Path(path)
    ext = p.suffix.lower()
    if ext in PDF_EXTENSIONS:
        with fitz.open(path) as doc:
            return doc.page_count
    if ext in IMAGE_EXTENSIONS:
        with Image.open(path) as img:
            return getattr(img, "n_frames", 1)
    return 0


def _render_pdf_page(doc: "fitz.Document", page_index_0: int, rotation: int, dpi: int) -> Image.Image:
    page = doc[page_index_0]
    # Combine existing page rotation with user-requested rotation.
    # get_pixmap already respects page.rotation; prerotate() adds the delta.
    scale = dpi / 72.0
    mat = fitz.Matrix(scale, scale).prerotate(rotation or 0)
    pix = page.get_pixmap(matrix=mat, alpha=False)
    image = Image.frombytes("RGB", (pix.width, pix.height), pix.samples)
    source_size = (image.height, image.width) if rotation % 180 else image.size
    image.info["batchocr_source_size"] = list(source_size)
    image.info["batchocr_source_to_image"] = matrix_for_rotation(*source_size, rotation)
    return image


def render_page_image(path: str, page: int, rotation: int = 0, dpi: int = 150) -> Image.Image:
    page = int(page)
    dpi = int(dpi)
    rotation = float(rotation)
    if rotation % 90:
        raise ValueError("Page rotation must be a multiple of 90 degrees")
    rotation = int(rotation) % 360
    if page < 1 or dpi <= 0:
        raise ValueError("Page and DPI must be positive")
    p = Path(path)
    ext = p.suffix.lower()
    if ext in PDF_EXTENSIONS:
        with fitz.open(path) as doc:
            if page > doc.page_count:
                raise ValueError(f"Page {page} is outside the document")
            return _render_pdf_page(doc, page - 1, rotation, dpi)
    if ext in IMAGE_EXTENSIONS:
        return _render_image_frame(path, page - 1, rotation)
    raise ValueError(f"Unsupported extension: {ext}")


def _render_image_frame(path: str, frame_idx: int, rotation: int) -> Image.Image:
    with Image.open(path) as source:
        if frame_idx < 0 or frame_idx >= getattr(source, "n_frames", 1):
            raise ValueError(f"Page {frame_idx + 1} is outside the image")
        source.seek(frame_idx)
        img = ImageOps.exif_transpose(source.copy())
    if img.mode not in ("RGB", "RGBA"):
        img = img.convert("RGB")
    source_size = img.size
    if rotation:
        # PIL rotate is CCW; user-facing rotation is CW. Negate.
        img = img.rotate(-rotation, expand=True, resample=Image.BICUBIC)
    img.info["batchocr_source_size"] = list(source_size)
    img.info["batchocr_source_to_image"] = matrix_for_rotation(*source_size, rotation)
    return img


def render_thumbnail(path: str, page: int, rotation: int = 0, dpi: int = 40) -> dict:
    """Render one page at the given DPI. `page` is 1-indexed."""
    p = Path(path)
    ext = p.suffix.lower()
    if ext in PDF_EXTENSIONS or ext in IMAGE_EXTENSIONS:
        img = render_page_image(path, page, rotation, dpi)
        # For bitmap inputs, scale down to thumbnail size
        max_dim = int(dpi * 10)  # dpi=40 → ~400px longest side
        img.thumbnail((max_dim, max_dim))
    else:
        raise ValueError(f"Unsupported extension: {ext}")
    return {"page": page, "data_uri": _pil_to_data_uri(img), "w": img.width, "h": img.height}


def render_thumbnails(path: str, rotations: dict[int, int] | None = None, dpi: int = 40) -> list[dict]:
    rotations = rotations or {}
    total = get_page_count(path)
    return [
        render_thumbnail(path, i + 1, int(rotations.get(i + 1, rotations.get(str(i + 1), 0))), dpi)
        for i in range(total)
    ]


def render_page(path: str, page: int, rotation: int = 0, dpi: int = 150) -> dict:
    """Full-size page (for post-OCR viewer). Same shape as render_thumbnail."""
    return render_thumbnail(path, page, rotation, dpi)


def render_preprocessing_preview(
    path: str,
    page: int = 1,
    rotation: int = 0,
    dpi: int = 150,
    preprocessing_options: dict | None = None,
) -> dict:
    """Render original + preprocessed page images for a before/after preview."""
    opts = preprocessing_options or {}
    duplex = opts.get("duplexRotate", opts.get("duplex_rotate", "none"))
    if (duplex == "even180" and int(page) % 2 == 0) or (duplex == "odd180" and int(page) % 2 == 1):
        rotation = (float(rotation) + 180) % 360
    original = render_page_image(path, page, rotation, dpi)

    def _resolve_denoise_level(raw):
        """Acceptă string ('light'/'medium'/'strong') sau int (3–30)."""
        if raw is None:
            return 5
        if isinstance(raw, (int, float)):
            return max(3, min(30, int(raw)))
        s = str(raw)
        mapping = {"light": 5, "medium": 12, "strong": 22}
        try:
            key = s.strip().lower()
            return mapping[key] if key in mapping else max(3, min(30, int(key)))
        except (ValueError, TypeError):
            return 5

    pre_source = original
    if opts.get("remove_stamps") or opts.get("removeStamps"):
        from .preprocessing import remove_stamps as _remove_stamps, detect_stamp_regions
        pre_source = _remove_stamps(original, detect_stamp_regions(original))
    if opts.get("enabled", True):
        processed = preprocess_for_ocr(
            pre_source,
            deskew=bool(opts.get("deskew", True)),
            binarize=bool(opts.get("binarize", True)),
            denoise=bool(opts.get("denoise", True)),
            auto_rotate=bool(opts.get("auto_rotate", opts.get("autoRotate", True))),
            auto_crop=bool(opts.get("auto_crop", opts.get("autoCrop", False))),
            remove_punch_holes=bool(opts.get("remove_punch_holes", opts.get("removePunchHoles", False))),
            denoise_level=_resolve_denoise_level(opts.get("denoise_level", opts.get("denoiseLevel"))),
            denoise_method=str(opts.get("denoise_method", opts.get("denoiseMethod", "auto")) or "auto"),
            binarize_method=str(opts.get("binarize_method", opts.get("binarizeMethod", "adaptive")) or "adaptive"),
            adaptive_block_size=int(opts.get("adaptive_block_size", opts.get("adaptiveBlockSize", 31)) or 31),
            adaptive_c=int(opts.get("adaptive_c", opts.get("adaptiveC", 15))),
            clahe=bool(opts.get("clahe", False)),
            clahe_clip_limit=float(opts.get("clahe_clip_limit", opts.get("claheClipLimit", 2.0)) or 2.0),
            sharpen=bool(opts.get("sharpen", False)),
            sharpen_strength=float(opts.get("sharpen_strength", opts.get("sharpenStrength", 1.0)) or 1.0),
            illum_norm=bool(opts.get("illum_norm", opts.get("illumNorm", False))),
            morph_open=bool(opts.get("morph_open", opts.get("morphOpen", False))),
            morph_open_kernel=int(opts.get("morph_open_kernel", opts.get("morphOpenKernel", 2)) or 2),
            morph_repair=bool(opts.get("morph_repair", opts.get("morphRepair", False))),
            morph_repair_kernel=int(opts.get("morph_repair_kernel", opts.get("morphRepairKernel", 2)) or 2),
            upscale=float(opts.get("upscale", 1.0) or 1.0),
        )
    else:
        processed = pre_source.copy()

    source_size, source_to_processed = image_geometry(processed)
    _, source_to_original = image_geometry(original)
    original_to_processed = compose_matrices(source_to_processed, invert_matrix(source_to_original))

    def _map_detected(region):
        raw = region.to_dict()
        result = transform_region(raw, original_to_processed, processed.size)
        x, y, w, h = [raw.get(key, 0) for key in ("x", "y", "w", "h")]
        result["quad"] = transform_points(
            [[x, y], [x + w, y], [x + w, y + h], [x, y + h]], original_to_processed,
        )
        return result

    # Detecție regiuni pentru panoul de management. Rulăm detecția pe imaginea
    # originală, nu pe imaginea deja binarizată, ca să nu clasificăm blocuri de
    # text ca figuri când adaptive threshold produce artefacte.
    table_regions = []
    column_regions = []
    figure_regions = []
    stamp_regions = []
    if opts.get("detect_tables") or opts.get("tableDetect"):
        from .preprocessing import detect_table_regions
        table_regions = [_map_detected(r) for r in detect_table_regions(original)]
    from .preprocessing import detect_column_regions
    column_regions = [_map_detected(r) for r in detect_column_regions(original)]
    if opts.get("detect_figures") or opts.get("figureDetect"):
        from .preprocessing import detect_figure_regions
        figure_regions = [_map_detected(r) for r in detect_figure_regions(original)]
    if opts.get("detect_stamps") or opts.get("stampDetect"):
        from .preprocessing import detect_stamp_regions
        stamp_regions = [_map_detected(r) for r in detect_stamp_regions(original)]

    manual_regions = []
    try:
        src = Path(str(path))
        p = src.with_suffix(src.suffix + ".prepregions.json")
        if p.is_file():
            data = json.loads(p.read_text(encoding="utf-8"))
            if not isinstance(data, dict) or not isinstance(data.get("regions", {}), dict):
                raise ValueError("Structura zonelor manuale este invalidă")
            raw_regions = data.get("regions", {}).get(str(page), [])
            if not isinstance(raw_regions, list):
                raise ValueError("Structura zonelor manuale este invalidă")
            manual_regions = [
                r for r in raw_regions
                if isinstance(r, dict) and str(r.get("source", "")).lower() != "detected"
            ]
    except (OSError, ValueError, TypeError, AttributeError) as exc:
        raise ValueError(f"Nu pot citi zonele manuale pentru {Path(path).name}: {exc}") from exc
    if manual_regions:
        from .ocr_engines import _apply_manual_non_text_regions
        processed = _apply_manual_non_text_regions(
            processed,
            [transform_normalized_region(r, source_to_processed, source_size, processed.size) for r in manual_regions],
            remove_stamps=bool(opts.get("remove_stamps", opts.get("removeStamps", False))),
        )

    return {
        "page": page,
        "original": {"data_uri": _pil_to_data_uri(original), "w": original.width, "h": original.height},
        "processed": {"data_uri": _pil_to_data_uri(processed), "w": processed.width, "h": processed.height},
        "table_regions": table_regions,
        "column_regions": column_regions,
        "figure_regions": figure_regions,
        "stamp_regions": stamp_regions,
        "manual_regions": manual_regions,
        "geometry": {"source_size": list(source_size), "processed_size": list(processed.size),
                     "source_to_processed": source_to_processed},
    }
