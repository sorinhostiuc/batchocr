import sys
from pathlib import Path


sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from common import docx_writer
from common.batch_processor import (
    _apply_line_end_hyphenation_option,
    _apply_ocr_layout_cleanup,
    _clean_ocr_layout_artifacts,
    _join_line_end_hyphenation,
    _merge_ocr_text_for_output,
    _merge_text_lines_to_paragraphs,
)


def test_join_line_end_hyphenated_words():
    text = "pre-\nședinte\nMONITO-\nRUL OFICIAL"

    assert _join_line_end_hyphenation(text) == "președinte\nMONITORUL OFICIAL"


def test_keep_normal_hyphens_and_dashes():
    text = "Cluj-\nNapoca\nart. 1 -\ntext\nnord-est\ndecret-\nlege\ntehnico-\nmateriale"

    assert _join_line_end_hyphenation(text) == (
        "Cluj-Napoca\nart. 1 -\ntext\nnord-est\ndecret-lege\ntehnico-materiale"
    )


def test_hyphenation_runs_before_plain_text_line_merge():
    text = "Acesta este un pre-\nședinte ales."

    assert _merge_ocr_text_for_output(text, join_hyphenated_line_breaks=True) == (
        "Acesta este un președinte ales."
    )
    assert _merge_ocr_text_for_output(text, join_hyphenated_line_breaks=False) == (
        "Acesta este un pre- ședinte ales."
    )


def test_detected_ocr_paragraphs_are_separated_by_blank_lines_for_docx():
    text = "Art. 1. — Primul articol.\nArt. 2. — Al doilea articol."

    assert _merge_text_lines_to_paragraphs(text) == (
        "Art. 1. — Primul articol.\n\nArt. 2. — Al doilea articol."
    )


def test_docx_writer_keeps_detected_ocr_paragraphs(tmp_path):
    text = _merge_text_lines_to_paragraphs(
        "Art. 1. — Primul articol.\nArt. 2. — Al doilea articol."
    )
    dest = tmp_path / "out.docx"

    docx_writer.write_plain(text, dest)

    assert docx_writer.extract_docx_text(dest) == text


def test_line_end_hyphenation_option_can_be_disabled():
    text = "pre-\nședinte"

    out_text, out_paragraphs = _apply_line_end_hyphenation_option(text, None, enabled=False)

    assert out_text == text
    assert out_paragraphs is None


def test_line_end_hyphenation_option_updates_structured_paragraphs():
    paragraphs = [("pre-\nședinte", {"level": 0})]

    out_text, out_paragraphs = _apply_line_end_hyphenation_option("", paragraphs, enabled=True)

    assert out_text == "președinte"
    assert out_paragraphs == [("președinte", {"level": 0})]


def test_ocr_layout_cleanup_restores_legal_breaks_and_signature_dates():
    text = (
        "Ministerului Energiei Electrice.Art. 2. — Textul următor. "
        "ION ILIESCU București, 5 ianuarie 1990."
    )

    assert _clean_ocr_layout_artifacts(text) == (
        "Ministerului Energiei Electrice.\n\n"
        "Art. 2. — Textul următor. ION ILIESCU\n\n"
        "București, 5 ianuarie 1990."
    )


def test_ocr_layout_cleanup_splits_structured_paragraphs_for_docx_blocks():
    paragraphs = [("Ministerului Energiei Electrice.Art. 2. — Textul următor.", 10.0)]

    out_text, out_paragraphs = _apply_ocr_layout_cleanup("", paragraphs)

    assert out_text == "Ministerului Energiei Electrice.\n\nArt. 2. — Textul următor."
    assert out_paragraphs == [
        ("Ministerului Energiei Electrice.", 10.0),
        ("Art. 2. — Textul următor.", 10.0),
    ]
