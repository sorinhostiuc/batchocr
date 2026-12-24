import math

import fitz
import pytest
from PIL import Image

from common.ocr_engines import PageOCR, PagedOCRResult
from common import searchable_pdf as pdf


def source_image(tmp_path):
    path = tmp_path / "source.png"
    Image.new("RGB", (400, 300), "white").save(path)
    return path


def test_searchable_pdf_preserves_romanian_unicode(tmp_path):
    source = source_image(tmp_path)
    text = "Știință și sănătate: ăâîșț ĂÂÎȘȚ"
    paged = PagedOCRResult(text, [PageOCR(1, 1, 0, 400, 300, words=[{"text": text, "bbox": [20, 40, 350, 30]}])])
    target = tmp_path / "out.pdf"
    pdf.write_searchable_pdf(str(source), target, paged, 72)
    with fitz.open(target) as doc:
        assert text in doc[0].get_text()
        assert doc[0].search_for("Știință")


@pytest.mark.parametrize("angle", [0, 90, 180, 270, 3.0])
def test_pdf_search_geometry_follows_ocr_quadrilateral(tmp_path, angle):
    source = source_image(tmp_path)
    a = math.radians(angle)
    vx = (100 * math.cos(a), 100 * math.sin(a))
    vy = (-20 * math.sin(a), 20 * math.cos(a))
    x, y = 200, 150
    quad = [[x, y], [x+vx[0], y+vx[1]], [x+vx[0]+vy[0], y+vx[1]+vy[1]], [x+vy[0], y+vy[1]]]
    xs, ys = zip(*quad)
    bbox = [min(xs), min(ys), max(xs)-min(xs), max(ys)-min(ys)]
    pg = PageOCR(1, 1, 0, 400, 300, words=[{"text": "GEOMETRY", "bbox": bbox, "bbox_quad": quad}])
    target = tmp_path / "out.pdf"
    pdf.write_searchable_pdf(str(source), target, PagedOCRResult("GEOMETRY", [pg]), 72)
    with fitz.open(target) as doc:
        line = next(block for block in doc[0].get_text("dict")["blocks"] if block.get("type") == 0)["lines"][0]
        assert line["dir"] == pytest.approx((math.cos(a), math.sin(a)), abs=0.002)
        rect = doc[0].search_for("GEOMETRY")[0]
        assert list(rect) == pytest.approx([min(xs), min(ys), max(xs), max(ys)], abs=1)


def test_pdf_with_existing_rotation_uses_unrotated_insertion_coordinates(tmp_path):
    source = tmp_path / "source.pdf"
    with fitz.open() as doc:
        page = doc.new_page(width=300, height=400)
        page.set_rotation(90)
        doc.save(source)
    pg = PageOCR(1, 1, 0, 400, 300, words=[{"text": "ROTATED", "bbox": [50, 60, 150, 20]}])
    target = tmp_path / "out.pdf"
    pdf.write_searchable_pdf(str(source), target, PagedOCRResult("ROTATED", [pg]), 72)
    with fitz.open(target) as doc:
        rect = doc[0].search_for("ROTATED")[0] * doc[0].rotation_matrix
        assert list(rect) == pytest.approx([50, 60, 200, 80], abs=1)


def test_remapped_geometry_can_be_redacted(tmp_path):
    source = source_image(tmp_path)
    pg = PageOCR(1, 1, 0, 400, 300, paragraphs=[{"text": "private@example.com", "bbox": [50, 60, 150, 20]}], geometry_transformed=True)
    pg.geometry_mapped = True
    paged = PagedOCRResult("private@example.com", [pg])
    plan = pdf.build_visual_redaction_plan(paged, {"enabled": True, "email": True, "name": False})
    target = tmp_path / "redacted.pdf"
    pg.paragraphs[0]["text"] = "[ANONIMIZAT]"
    result = pdf.write_searchable_pdf(str(source), target, paged, 72, visual_redaction=True, redaction_regions=plan)
    assert result["redaction_count"] == 1
    assert "warning" not in result
    with fitz.open(target) as doc:
        pix = doc[0].get_pixmap()
        assert pix.pixel(100, 70) == (0, 0, 0)


@pytest.mark.parametrize("rotation", [0, 90, 180, 270])
def test_manual_anon_box_follows_user_page_rotation(rotation):
    from common.anonymizer import _manual_rectangles_for_page
    from common.geometry import matrix_for_rotation, transform_normalized_region
    dimensions = (400, 300) if rotation % 180 == 0 else (300, 400)
    pg = PageOCR(1, 3, rotation, *dimensions)
    box = {"x": 10, "y": 20, "w": 30, "h": 10}
    expected = transform_normalized_region(box, matrix_for_rotation(400, 300, rotation), (400, 300), dimensions)
    rect = _manual_rectangles_for_page({"3": [box]}, pg)[0]
    assert rect == pytest.approx([expected["x"]*dimensions[0]/100, expected["y"]*dimensions[1]/100,
                                expected["w"]*dimensions[0]/100, expected["h"]*dimensions[1]/100])


def test_pdf_text_layer_does_not_change_rendered_source_pixels(tmp_path):
    source = source_image(tmp_path)
    pg = PageOCR(1, 1, 0, 400, 300, words=[{"text": "Știință", "bbox": [50, 60, 150, 20]}])
    target = tmp_path / "out.pdf"
    pdf.write_searchable_pdf(str(source), target, PagedOCRResult("Știință", [pg]), 72)
    with fitz.open(target) as doc:
        pix = doc[0].get_pixmap(alpha=False)
        assert pix.samples == b"\xff" * (pix.width * pix.height * 3)
