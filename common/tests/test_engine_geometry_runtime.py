from pathlib import Path
from types import SimpleNamespace
import json

import fitz
import pytest
from PIL import Image

from common import ocr_engines as oe
from common.geometry import transform_bbox


MATRIX = [[0, -2, 560], [2, 0, -20], [0, 0, 1]]
SOURCE_BBOX = [50, 80, 40, 20]
PROCESSED_BBOX = [360, 80, 40, 80]


def prepared_image():
    image = Image.new("RGB", (520, 360), "white")
    image.info.update(batchocr_source_size=[200, 300], batchocr_source_to_image=MATRIX,
                      batchocr_geometry_transformed=True)
    return image


@pytest.mark.parametrize("engine_cls", [oe.TesseractEngine, oe.OSNativeEngine, oe.RapidOCREngine])
@pytest.mark.parametrize("blank", [False, True])
def test_all_raster_engines_map_crop_rotation_upscale_back_to_source(engine_cls, blank, monkeypatch):
    import pytesseract
    engine = engine_cls(use_preprocessing=True, skip_blank_pages=blank)
    monkeypatch.setattr(engine, "_prepare_image", lambda _: (prepared_image(), [], [], []))
    monkeypatch.setattr(oe, "_load_manual_preprocess_regions", lambda *_: [])
    monkeypatch.setattr(oe, "_should_skip_blank_page", lambda *_: blank)
    raw = Image.new("RGB", (200, 300), "white")
    monkeypatch.setattr(oe, "_iter_pages_as_images", lambda *_: iter([raw]))
    monkeypatch.setattr(oe, "_count_input_pages", lambda *_: 1)
    lines = [{"text": "MAPPED TEXT", "bbox": list(PROCESSED_BBOX), "words": []}]
    if engine_cls is oe.TesseractEngine:
        x, y, w, h = PROCESSED_BBOX
        monkeypatch.setattr(pytesseract, "image_to_data", lambda *_a, **_k: {
            "text": ["MAPPED TEXT"], "left": [x], "top": [y], "width": [w], "height": [h],
            "block_num": [1], "par_num": [1], "line_num": [1], "conf": [95],
        })
    elif engine_cls is oe.OSNativeEngine:
        monkeypatch.setattr(engine, "_ocr_image_batch", lambda _: [lines])
    else:
        monkeypatch.setattr(engine, "_lazy_init", lambda: None)
        monkeypatch.setattr(engine, "_ocr_single_image", lambda _: lines)
    page = engine.process_pdf_paged("input.pdf").pages[0]
    assert page.geometry_transformed and page.geometry_mapped
    assert (page.width_px, page.height_px) == (200, 300)
    if not blank:
        assert page.paragraphs[0]["bbox"] == pytest.approx(SOURCE_BBOX)
        assert len(page.paragraphs[0]["bbox_quad"]) == 4
        assert page.paragraphs[0]["layout_bbox"] == PROCESSED_BBOX
    assert (page.layout_width_px, page.layout_height_px) == (520, 360)


def test_manual_region_percentages_follow_crop_rotation_and_upscale():
    region = {"type": "table", "x": 25, "y": 80 / 3, "w": 20, "h": 20 / 3}
    mapped = oe._manual_regions_for_image([region], prepared_image())[0]
    assert [mapped[k] for k in ("x", "y", "w", "h")] == pytest.approx([36000 / 520, 8000 / 360, 4000 / 520, 8000 / 360])
    assert oe._manual_regions_for_image([mapped], prepared_image())[0] == mapped


def test_unknown_legacy_geometry_never_claims_to_be_mapped():
    image = Image.new("RGB", (50, 100))
    image.info["batchocr_geometry_transformed"] = True
    page = oe.PageOCR(1, 1, 0, 50, 100, geometry_transformed=True)
    assert not oe._map_page_to_source(page, image).geometry_mapped
    with pytest.raises(ValueError, match="Zonele manuale"):
        oe._manual_regions_for_image([{"x": 1, "y": 1, "w": 20, "h": 20}], image)


@pytest.mark.parametrize("blank", [False, True])
def test_docling_converts_prepared_pdf_then_maps_coordinates_back(tmp_path, monkeypatch, blank):
    source = tmp_path / "source.pdf"
    source.write_bytes(b"fixture")
    engine = oe.DoclingEngine(use_preprocessing=True, dpi=300, skip_blank_pages=blank)
    monkeypatch.setattr(oe, "_should_skip_blank_page", lambda *_: blank)
    monkeypatch.setattr(engine, "_lazy_init", lambda: None)
    monkeypatch.setattr(engine, "_prepare_image", lambda _: (prepared_image(), [], [], []))
    monkeypatch.setattr(oe, "_iter_pages_as_images", lambda *_: iter([Image.new("RGB", (200, 300))]))
    monkeypatch.setattr(oe, "_load_manual_preprocess_regions", lambda *_: [])
    captured = {}
    def convert(path):
        assert path != str(source)
        with fitz.open(path) as doc:
            captured["size"] = (doc[0].rect.width, doc[0].rect.height)
        x, y, w, h = [value * 72 / 300 for value in PROCESSED_BBOX]
        bbox = SimpleNamespace(l=x, t=y, r=x+w, b=y+h, coord_origin="TOPLEFT")
        item = SimpleNamespace(text="MAPPED DOCLING", label="text", prov=[SimpleNamespace(page_no=1, bbox=bbox)])
        document = SimpleNamespace(
            pages={1: SimpleNamespace(size=SimpleNamespace(width=520*72/300, height=360*72/300))},
            iterate_items=lambda: iter([(item, 0)]),
        )
        return SimpleNamespace(document=document)
    monkeypatch.setattr(engine, "_convert", convert)
    page = engine.process_pdf_paged(str(source)).pages[0]
    if blank:
        assert not captured
    else:
        assert captured["size"] == pytest.approx((520*72/300, 360*72/300))
    assert page.geometry_transformed and page.geometry_mapped
    if blank:
        assert not page.paragraphs
    else:
        assert page.paragraphs[0]["bbox"] == pytest.approx(SOURCE_BBOX)
    assert (page.width_px, page.height_px) == (200, 300)


def test_working_pdf_manual_regions_rotate_without_mutating_source(tmp_path):
    from common.batch_processor import _copy_manual_preprocess_regions
    source, working = tmp_path / "source.pdf", tmp_path / "working.pdf"
    sidecar = source.with_suffix(".pdf.prepregions.json")
    payload = {"regions": {"3": [{"type": "figure", "x": 10, "y": 20, "w": 30, "h": 40}]}}
    sidecar.write_text(json.dumps(payload), encoding="utf-8")
    _copy_manual_preprocess_regions(str(source), str(working), {3: 90})
    copied = json.loads(working.with_suffix(".pdf.prepregions.json").read_text(encoding="utf-8"))
    region = copied["regions"]["3"][0]
    assert [region[k] for k in ("x", "y", "w", "h")] == pytest.approx([40, 10, 40, 30])
    assert json.loads(sidecar.read_text(encoding="utf-8")) == payload


def test_docling_manual_table_lookup_uses_original_page_number(tmp_path, monkeypatch):
    source = tmp_path / "selected.pdf"
    requested = []
    monkeypatch.setattr(oe, "_has_manual_preprocess_regions", lambda *_: True)
    monkeypatch.setattr(oe, "_iter_pages_as_images", lambda *_: iter([Image.new("RGB", (100, 200), "white")]))
    monkeypatch.setattr(oe, "_load_manual_preprocess_regions", lambda _path, page: requested.append(page) or [])
    with oe._manual_preprocessed_pdf(str(source), 300, page_map=[3]) as prepared:
        assert Path(prepared).is_file()
    assert requested == [3]


def test_manual_table_grid_follows_rotated_selection_axes(monkeypatch):
    import pytesseract
    from PIL import ImageDraw
    image = Image.new("RGB", (100, 100), "white")
    draw = ImageDraw.Draw(image)
    for box, color in [((0, 0, 49, 49), "red"), ((50, 0, 99, 49), "green"),
                       ((0, 50, 49, 99), "blue"), ((50, 50, 99, 99), "yellow")]:
        draw.rectangle(box, fill=color)
    colors = {(255, 0, 0): "red", (0, 128, 0): "green", (0, 0, 255): "blue", (255, 255, 0): "yellow"}
    monkeypatch.setattr(pytesseract, "image_to_string", lambda cell, **_: colors[cell.getpixel((cell.width // 2, cell.height // 2))])
    region = {"x": 20, "y": 20, "w": 60, "h": 60, "rows": 2, "cols": 2,
              "quad": [[80, 20], [80, 80], [20, 80], [20, 20]]}
    assert oe._ocr_manual_table_region(image, region, "eng") == "| green | yellow |\n| --- | --- |\n| red | blue |"


def test_empty_manual_table_does_not_replace_source_text(monkeypatch):
    import pytesseract
    monkeypatch.setattr(pytesseract, "image_to_string", lambda *_a, **_k: " \n")
    assert oe._ocr_manual_table_region(Image.new("RGB", (100, 100)), {"x": 10, "y": 10, "w": 80, "h": 80}, "eng") is None


def test_rotated_manual_mask_does_not_erase_enclosing_box_corners():
    image = Image.new("RGB", (100, 100), "black")
    region = {"type": "figure", "action": "remove", "x": 20, "y": 20, "w": 60, "h": 60,
              "quad": [[50, 20], [80, 50], [50, 80], [20, 50]]}
    masked = oe._apply_manual_non_text_regions(image, [region])
    assert masked.getpixel((50, 50)) == (255, 255, 255)
    assert masked.getpixel((22, 22)) == (0, 0, 0)


def test_docx_layout_uses_upright_boxes_after_inverse_mapping(tmp_path):
    from common.batch_processor import _paged_layout_to_docx_paragraphs
    from common.md_json_writer import write_markdown, write_structured_json
    page = oe.PageOCR(1, 1, 0, 200, 300,
                     paragraphs=[{"id": "a", "text": "First paragraph", "bbox": [150, 200, 10, 50], "layout_bbox": [10, 10, 50, 10]},
                                 {"id": "b", "text": "Second paragraph", "bbox": [100, 10, 10, 50], "layout_bbox": [10, 100, 50, 10]}],
                     layout_width_px=300, layout_height_px=200, geometry_mapped=True)
    paged = oe.PagedOCRResult("First paragraph\n\nSecond paragraph", [page])
    assert [t for t, _h in _paged_layout_to_docx_paragraphs(paged)] == ["First paragraph", "Second paragraph"]
    markdown = write_markdown(paged.text, tmp_path / "out.md", paged=paged).read_text(encoding="utf8")
    assert markdown.index("First paragraph") < markdown.index("Second paragraph")
    exported = json.loads(write_structured_json(paged.text, tmp_path / "out.json", paged=paged).read_text(encoding="utf8"))
    assert exported["pages"][0]["paragraphs"][0]["layout_bbox"] == [10, 10, 50, 10]


def test_docling_native_pdf_dimensions_match_renderer_rounding(tmp_path, monkeypatch):
    source = tmp_path / "fractional.pdf"
    with fitz.open() as doc:
        doc.new_page(width=595.28, height=841.89)
        doc.save(source)
    with fitz.open(source) as doc:
        size = doc[0].rect
        pix = doc[0].get_pixmap(dpi=300)
        expected_size = (pix.width, pix.height)
    engine = oe.DoclingEngine(dpi=300)
    monkeypatch.setattr(engine, "_lazy_init", lambda: None)
    document = SimpleNamespace(pages={1: SimpleNamespace(size=SimpleNamespace(width=size.width, height=size.height))}, iterate_items=lambda: iter([]))
    monkeypatch.setattr(engine, "_convert", lambda _: SimpleNamespace(document=document))
    page = engine.process_pdf_paged(str(source)).pages[0]
    assert (page.width_px, page.height_px) == expected_size


def test_detected_regions_map_back_to_source_pixels():
    region = dict(zip(("x", "y", "w", "h"), PROCESSED_BBOX))
    page = oe.PageOCR(1, 1, 0, 520, 360, table_regions=[dict(region)], figure_regions=[dict(region)], stamp_regions=[dict(region)])
    mapped = oe._map_page_to_source(page, prepared_image())
    for attr in ("table_regions", "figure_regions", "stamp_regions"):
        assert [getattr(mapped, attr)[0][k] for k in ("x", "y", "w", "h")] == pytest.approx(SOURCE_BBOX)


def test_manual_column_order_handles_user_and_preprocessing_rotations():
    from common.batch_processor import _apply_column_reading_order
    page = oe.PageOCR(1, 3, 90, 200, 100, layout_width_px=100, layout_height_px=200,
                     source_to_layout=[[0, 1, 0], [-1, 0, 200], [0, 0, 1]],
                     paragraphs=[{"text": "Right first row", "bbox": [170, 60, 10, 20], "layout_bbox": [60, 20, 20, 10]},
                                 {"text": "Left last row", "bbox": [70, 10, 10, 20], "layout_bbox": [10, 120, 20, 10]}])
    columns = {3: [{"type": "column", "x": 10, "y": 10, "w": 30, "h": 80},
                   {"type": "column", "x": 60, "y": 10, "w": 30, "h": 80}]}
    result = _apply_column_reading_order(oe.PagedOCRResult("", [page]), columns)
    assert [p["text"] for p in result.pages[0].paragraphs] == ["Left last row", "Right first row"]
