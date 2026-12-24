import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from common.batch_processor import _classify_layout_paragraphs
from common.batch_processor import _paged_layout_to_docx_paragraphs
from common.batch_processor import BatchProcessor
from common.ocr_engines import PageOCR, PagedOCRResult


def test_classify_article_start_from_template_regex():
    template = {
        "region_classes": [
            {
                "name": "article_start",
                "detect_when": {
                    "line_regex": r"^(Art\.?\s*[0-9]+\.|Articol unic\.)"
                },
            },
        ]
    }
    page = {
        "paragraphs": [
            {
                "text": "Art. 1. - Se aprobă legea.",
                "kind": "paragraph",
                "bbox": [10, 20, 100, 12],
            }
        ]
    }

    _classify_layout_paragraphs(page, template)

    assert page["paragraphs"][0]["layout_class"] == "article_start"
    assert page["paragraphs"][0]["kind"] == "article_start"


def test_classify_act_title_from_contains_any_and_uppercase():
    template = {
        "region_classes": [
            {
                "name": "act_title",
                "detect_when": {
                    "contains_any": ["LEGE"],
                    "uppercase_ratio_high": True,
                },
            },
        ]
    }
    page = {
        "paragraphs": [
            {
                "text": "LEGE PRIVIND ORGANIZAREA MONITORULUI OFICIAL",
                "kind": "paragraph",
                "bbox": [10, 20, 100, 12],
            }
        ]
    }

    _classify_layout_paragraphs(page, template)

    assert page["paragraphs"][0]["layout_class"] == "act_title"


def test_classify_signature_block_from_contains_any():
    template = {
        "region_classes": [
            {
                "name": "signature_block",
                "detect_when": {
                    "contains_any": ["PREȘEDINTELE", "PRIM-MINISTRU"],
                },
            },
        ]
    }
    page = {
        "paragraphs": [
            {
                "text": "PREȘEDINTELE ROMÂNIEI",
                "kind": "paragraph",
                "bbox": [10, 20, 100, 12],
            }
        ]
    }

    _classify_layout_paragraphs(page, template)

    assert page["paragraphs"][0]["layout_class"] == "signature_block"


def test_batch_processor_accepts_layout_template_id():
    processor = BatchProcessor(
        source_dirs=[],
        dest_dir="",
        layout_template_id="monitor_oficial_universal_layout_template_v1",
    )

    assert processor.layout_template_id == "monitor_oficial_universal_layout_template_v1"


def test_paged_layout_uses_act_title_as_docx_heading():
    paged = PagedOCRResult(
        text="LEGE PRIVIND ORGANIZAREA",
        pages=[
            PageOCR(
                page=1,
                original_page=1,
                rotation_applied=0,
                width_px=1000,
                height_px=1400,
                paragraphs=[
                    {
                        "text": "LEGE PRIVIND ORGANIZAREA",
                        "kind": "act_title",
                        "layout_class": "act_title",
                        "bbox": [100, 100, 500, 12],
                    }
                ],
            )
        ],
    )

    paragraphs = _paged_layout_to_docx_paragraphs(paged)

    assert paragraphs == [("LEGE PRIVIND ORGANIZAREA", 22.0)]
