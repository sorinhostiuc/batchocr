from copy import deepcopy

import fitz
import pytest

from common.anonymizer import anonymize_paged_result
from common.ocr_engines import PageOCR, PagedOCRResult
from common.searchable_pdf import (
    VisualRedactionError,
    build_visual_redaction_plan,
    write_searchable_pdf,
)


def _options(**overrides):
    options = {
        "enabled": True,
        "cnp": True,
        "email": True,
        "phone": True,
        "address": True,
        "name": True,
        "name_mode": "rules",
        "id_series": True,
    }
    options.update(overrides)
    return options


def _paged(words, paragraphs, text=None):
    return PagedOCRResult(
        text=text if text is not None else "\n".join(p["text"] for p in paragraphs),
        pages=[PageOCR(
            page=1,
            original_page=1,
            rotation_applied=0,
            width_px=300,
            height_px=200,
            paragraphs=paragraphs,
            words=words,
        )],
    )


def test_word_boxes_map_name_pair_to_a_tight_redaction_region():
    words = [
        {"text": "ION", "bbox": [20, 30, 25, 12], "para_id": "p1"},
        {"text": "POPESCU", "bbox": [50, 30, 55, 12], "para_id": "p1"},
        {"text": "PUBLIC", "bbox": [112, 30, 50, 12], "para_id": "p1"},
    ]
    paged = _paged(words, [{"id": "p1", "bbox": [20, 30, 142, 12], "text": "ION POPESCU PUBLIC"}])

    plan = build_visual_redaction_plan(paged, _options(cnp=False, email=False, phone=False, address=False, id_series=False))

    assert plan[1] == [[20.0, 30.0, 85.0, 12.0]]


def test_paragraph_only_engine_uses_conservative_whole_paragraph_redaction():
    paragraph = {"id": "p1", "bbox": [15, 25, 240, 35], "text": "CNP: 1960522123450"}
    paged = _paged([], [paragraph])

    plan = build_visual_redaction_plan(paged, _options(name=False))

    assert plan == {1: [[15.0, 25.0, 240.0, 35.0]]}


def test_sensitive_text_without_geometry_fails_closed():
    paged = _paged([], [{"id": "p1", "text": "CNP: 1960522123450"}])

    with pytest.raises(VisualRedactionError, match="fără bbox"):
        build_visual_redaction_plan(paged, _options(name=False))


def test_multiword_sensitive_text_with_partial_word_geometry_fails_closed():
    words = [
        {"text": "ION", "bbox": [20, 30, 25, 12], "para_id": "p1"},
        {"text": "POPESCU", "para_id": "p1"},
    ]
    paged = _paged(words, [{"id": "p1", "bbox": [20, 30, 90, 12], "text": "ION POPESCU"}])

    with pytest.raises(VisualRedactionError, match="bbox incomplet"):
        build_visual_redaction_plan(
            paged,
            _options(cnp=False, email=False, phone=False, address=False, id_series=False),
        )


def test_sensitive_global_text_without_page_mapping_fails_closed():
    paged = _paged([], [{"id": "p1", "bbox": [10, 10, 100, 20], "text": "text public"}], text="CNP 1960522123450")

    with pytest.raises(VisualRedactionError, match="fără pagină mapată"):
        build_visual_redaction_plan(paged, _options(name=False))


def test_manual_percentage_box_is_included_even_without_detected_text():
    paged = _paged([], [{"id": "p1", "bbox": [10, 10, 100, 20], "text": "text public"}])

    plan = build_visual_redaction_plan(
        paged,
        _options(),
        {"1": [{"x": 10, "y": 20, "w": 30, "h": 25, "label": ""}]},
    )

    assert plan == {1: [[30.0, 40.0, 90.0, 50.0]]}


def test_unlabeled_manual_box_removes_overlapping_search_text():
    secret = "SECRET-CUSTOM"
    paragraphs = [{"id": "p1", "bbox": [30, 40, 120, 20], "text": secret}]
    words = [{"text": secret, "bbox": [30, 40, 120, 20], "para_id": "p1"}]
    paged = _paged(words, paragraphs)
    boxes = {"1": [{"x": 10, "y": 20, "w": 40, "h": 10, "label": ""}]}

    anonymized = anonymize_paged_result(
        paged,
        _options(cnp=False, email=False, phone=False, address=False, name=False, id_series=False),
        manual_boxes=boxes,
    )

    assert anonymized.pages[0].paragraphs[0]["text"] == "[ANONIMIZAT]"
    assert secret not in anonymized.text


def test_visual_pdf_redaction_removes_original_text_and_burns_black_pixels(tmp_path):
    secret = "1960522123450"
    source = tmp_path / "source.pdf"
    destination = tmp_path / "redacted.searchable.pdf"

    doc = fitz.open()
    page = doc.new_page(width=300, height=200)
    page.insert_text((30, 60), f"CNP {secret} PUBLIC", fontsize=14)
    secret_rect = page.search_for(secret)[0]
    label_rect = page.search_for("CNP")[0]
    public_rect = page.search_for("PUBLIC")[0]
    doc.save(source)
    doc.close()

    para_x0 = label_rect.x0
    para_y0 = min(label_rect.y0, secret_rect.y0, public_rect.y0)
    para_x1 = public_rect.x1
    para_y1 = max(label_rect.y1, secret_rect.y1, public_rect.y1)
    words = [
        {"text": "CNP", "bbox": [label_rect.x0, label_rect.y0, label_rect.width, label_rect.height], "para_id": "p1"},
        {"text": secret, "bbox": [secret_rect.x0, secret_rect.y0, secret_rect.width, secret_rect.height], "para_id": "p1"},
        {"text": "PUBLIC", "bbox": [public_rect.x0, public_rect.y0, public_rect.width, public_rect.height], "para_id": "p1"},
    ]
    paragraphs = [{
        "id": "p1",
        "bbox": [para_x0, para_y0, para_x1 - para_x0, para_y1 - para_y0],
        "text": f"CNP {secret} PUBLIC",
    }]
    original_paged = _paged(words, paragraphs)
    options = _options(name=False, email=False, phone=False, address=False, id_series=False)
    plan = build_visual_redaction_plan(original_paged, options)
    anonymized_paged = anonymize_paged_result(deepcopy(original_paged), options)

    result = write_searchable_pdf(
        str(source),
        destination,
        anonymized_paged,
        dpi=72,
        visual_redaction=True,
        redaction_regions=plan,
    )

    assert result["ok"] is True
    assert result["visual_redaction"] is True
    assert result["redaction_count"] >= 1
    with fitz.open(destination) as redacted:
        extracted = redacted[0].get_text("text")
        assert secret not in extracted
        assert "[CNP]" in extracted
        assert "PUBLIC" in extracted

        pixmap = redacted[0].get_pixmap(matrix=fitz.Matrix(1, 1), alpha=False)
        cx = max(0, min(pixmap.width - 1, int(secret_rect.x0 + secret_rect.width / 2)))
        cy = max(0, min(pixmap.height - 1, int(secret_rect.y0 + secret_rect.height / 2)))
        pixel = pixmap.pixel(cx, cy)
        assert max(pixel[:3]) <= 5
