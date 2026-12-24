import sys
from pathlib import Path


sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from common.ocr_engines import _words_to_markdown_table
from common.ocr_engines import get_engine


def _word(text, x, y, w=32, h=12):
    return {"text": text, "bbox": [x, y, w, h]}


def test_words_to_markdown_table_keeps_monitor_horizontal_table_to_five_columns():
    words = []
    rows = [
        [("Statele", 10), ("membre", 54), ("Procentul", 220), ("de", 288), ("distribuție", 312), ("Numărul", 382), ("de", 446), ("titluri", 470), ("Cursul", 570), ("de", 625), ("schimb", 648), ("Contribuții", 720), ("în", 805), ("moneda", 828), ("națională", 890)],
        [("BELGIA", 10), ("3,3", 240), ("330", 420), ("0,02", 590), ("16.500.000", 770)],
        [("DANEMARCA", 10), ("1,8", 240), ("180", 420), ("0,1448", 590), ("1.243.094", 770)],
        [("FRANȚA", 10), ("18,4", 240), ("1.840", 420), ("0,002857", 590), ("644.032.202", 770)],
        [("ITALIA", 10), ("18,4", 240), ("1.840", 420), ("0,00154", 590), ("1.194.805.195", 770)],
    ]
    for row_idx, row in enumerate(rows):
        for text, x in row:
            words.append(_word(text, x, 20 + row_idx * 26, max(22, len(text) * 7)))

    md = _words_to_markdown_table(words)

    assert md is not None
    assert "| BELGIA | 3,3 | 330 | 0,02 | 16.500.000 |" in md
    assert "| FRANȚA | 18,4 | 1.840 | 0,002857 | 644.032.202 |" in md
    assert "18,4 | 1,8 | 18,4" not in md
    assert len(md.splitlines()[0].strip("|").split("|")) == 5


def test_rapidocr_engine_receives_table_detection_preprocessing_options():
    engine = get_engine(
        "rapidocr",
        preprocessing_options={"detect_tables": True},
    )

    assert engine.preprocessing_options["detect_tables"] is True
