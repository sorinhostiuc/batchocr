import sys
from pathlib import Path


sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from common.batch_processor import _paged_layout_to_docx_paragraphs
from common.batch_processor import _apply_column_reading_order
from common.ocr_engines import PageOCR, PagedOCRResult
from common.reading_order import detect_column_count, order_layout_items


def _line(text, x, y, w=360, h=22, kind="paragraph"):
    return {"text": text, "bbox": [x, y, w, h], "kind": kind}


def _texts(items):
    return [item["text"] for item in items]


def test_two_column_lines_are_read_column_by_column():
    lines = [
        _line("Titlu central", 260, 40, 470, 28, "heading"),
        _line("stanga 1", 80, 120),
        _line("dreapta 1", 560, 122),
        _line("stanga 2", 80, 150),
        _line("dreapta 2", 560, 152),
        _line("stanga 3", 80, 180),
        _line("dreapta 3", 560, 182),
    ]

    assert detect_column_count(lines, page_width=1000, page_height=1200) == 2
    assert _texts(order_layout_items(lines, page_width=1000, page_height=1200)) == [
        "Titlu central",
        "stanga 1",
        "stanga 2",
        "stanga 3",
        "dreapta 1",
        "dreapta 2",
        "dreapta 3",
    ]


def test_single_column_keeps_top_to_bottom_order():
    lines = [
        _line("rand 1", 90, 100, 760),
        _line("rand 2 indentat", 140, 135, 700),
        _line("rand 3", 100, 170, 750),
        _line("rand 4", 115, 205, 725),
    ]

    assert detect_column_count(lines, page_width=1000, page_height=1200) == 1
    assert _texts(order_layout_items(lines, page_width=1000, page_height=1200)) == [
        "rand 1",
        "rand 2 indentat",
        "rand 3",
        "rand 4",
    ]


def test_full_width_heading_splits_column_bands():
    lines = [
        _line("Titlu unu", 250, 40, 500, 28, "heading"),
        _line("A stanga 1", 80, 120),
        _line("A dreapta 1", 560, 122),
        _line("A stanga 2", 80, 150),
        _line("A dreapta 2", 560, 152),
        _line("Titlu doi", 270, 240, 460, 28, "heading"),
        _line("B stanga 1", 80, 320),
        _line("B dreapta 1", 560, 322),
        _line("B stanga 2", 80, 350),
        _line("B dreapta 2", 560, 352),
    ]

    assert _texts(order_layout_items(lines, page_width=1000, page_height=1200)) == [
        "Titlu unu",
        "A stanga 1",
        "A stanga 2",
        "A dreapta 1",
        "A dreapta 2",
        "Titlu doi",
        "B stanga 1",
        "B stanga 2",
        "B dreapta 1",
        "B dreapta 2",
    ]


def test_docx_paragraph_merge_uses_column_reading_order():
    paged = PagedOCRResult(
        text="",
        pages=[
            PageOCR(
                page=1,
                original_page=1,
                rotation_applied=0,
                width_px=1000,
                height_px=1200,
                paragraphs=[
                    _line("stanga 1", 80, 120),
                    _line("dreapta 1", 560, 122),
                    _line("stanga 2", 80, 150),
                    _line("dreapta 2", 560, 152),
                    _line("stanga 3", 80, 180),
                    _line("dreapta 3", 560, 182),
                ],
                words=[],
            )
        ],
    )

    blocks = [text for text, height in _paged_layout_to_docx_paragraphs(paged) if text.strip()]

    assert blocks == [
        "stanga 1",
        "stanga 2",
        "stanga 3",
        "dreapta 1",
        "dreapta 2",
        "dreapta 3",
    ]


def test_manual_column_regions_apply_per_vertical_band_not_across_tables():
    paged = PagedOCRResult(
        text="",
        pages=[
            PageOCR(
                page=1,
                original_page=1,
                rotation_applied=0,
                width_px=1000,
                height_px=1400,
                paragraphs=[
                    _line("titlu full width", 80, 80, 820, 30, "heading"),
                    _line("sus stanga 1", 80, 150),
                    _line("sus dreapta 1", 560, 152),
                    _line("sus stanga 2", 80, 185),
                    _line("sus dreapta 2", 560, 187),
                    _line("| tabel | aici |", 110, 360, 760, 130, "table"),
                    _line("jos stanga 1", 80, 620),
                    _line("jos dreapta 1", 560, 622),
                    _line("jos stanga 2", 80, 655),
                    _line("jos dreapta 2", 560, 657),
                    _line("final full width", 100, 900, 800),
                ],
                words=[],
            )
        ],
    )
    columns = {
        1: [
            {"type": "column", "x": 6, "y": 10, "w": 42, "h": 14},
            {"type": "column", "x": 54, "y": 10, "w": 42, "h": 14},
            {"type": "column", "x": 6, "y": 43, "w": 42, "h": 12},
            {"type": "column", "x": 54, "y": 43, "w": 42, "h": 12},
        ]
    }

    _apply_column_reading_order(paged, columns)

    assert [p["text"] for p in paged.pages[0].paragraphs] == [
        "titlu full width",
        "sus stanga 1",
        "sus stanga 2",
        "sus dreapta 1",
        "sus dreapta 2",
        "| tabel | aici |",
        "jos stanga 1",
        "jos stanga 2",
        "jos dreapta 1",
        "jos dreapta 2",
        "final full width",
    ]


def test_docx_paragraph_merge_joins_hyphenated_line_breaks():
    paged = PagedOCRResult(
        text="",
        pages=[
            PageOCR(
                page=1,
                original_page=1,
                rotation_applied=0,
                width_px=1000,
                height_px=1200,
                paragraphs=[
                    _line("pre-", 80, 120, 760),
                    _line("ședinte ales.", 80, 150, 760),
                    _line("decret-", 80, 210, 760),
                    _line("lege", 80, 240, 760),
                ],
                words=[],
            )
        ],
    )

    blocks = [text for text, height in _paged_layout_to_docx_paragraphs(paged) if text.strip()]

    assert blocks == [
        "președinte ales.",
        "decret-lege",
    ]
