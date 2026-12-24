import sys
from pathlib import Path


sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from PIL import Image, ImageDraw

from common.preprocessing import detect_column_regions, detect_table_regions


def _page(width=1000, height=1400):
    return Image.new("RGB", (width, height), "white")


def _text_lines(draw, x, y, width, count, step=28, h=7):
    for idx in range(count):
        line_w = width if idx % 4 else int(width * 0.82)
        draw.rectangle([x, y + idx * step, x + line_w, y + idx * step + h], fill="black")


def _horizontal_table(draw, x, y, width, rows=9, row_h=34):
    for row in range(rows + 1):
        yy = y + row * row_h
        draw.rectangle([x, yy, x + width, yy + 2], fill="black")
    col_x = [x + 24, x + 215, x + 390, x + 565, x + 745]
    for row in range(rows):
        yy = y + 11 + row * row_h
        for col, cx in enumerate(col_x):
            draw.rectangle([cx, yy, cx + (120 if col == 0 else 70), yy + 8], fill="black")


def test_single_column_page_with_wide_table_does_not_become_two_columns():
    img = _page()
    draw = ImageDraw.Draw(img)
    _text_lines(draw, 120, 110, 690, 10)
    _horizontal_table(draw, 90, 470, 820, rows=10)
    _text_lines(draw, 120, 900, 690, 8)

    assert detect_table_regions(img)
    assert detect_column_regions(img) == []


def test_two_column_band_below_table_is_detected_below_table_area():
    img = _page()
    draw = ImageDraw.Draw(img)
    _text_lines(draw, 140, 95, 680, 7)
    _horizontal_table(draw, 90, 350, 820, rows=6)
    _text_lines(draw, 95, 690, 345, 14)
    _text_lines(draw, 560, 690, 345, 14)

    tables = detect_table_regions(img)
    columns = detect_column_regions(img)

    assert tables
    assert len(columns) == 2
    assert min(c.y for c in columns) > max(t.y + t.h for t in tables) - 80
