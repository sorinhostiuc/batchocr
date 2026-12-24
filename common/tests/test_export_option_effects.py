"""Export selections must change the real artifact without discarding content."""
import json
from pathlib import Path
import sys
import types
import xml.etree.ElementTree as ET

import fitz
import pytest
from docx import Document

from common import batch_processor as bp, docx_writer, html_writer, md_json_writer
from common.markdown_tables import split_markdown_row
from common.ocr_engines import OCREngineBase, PageOCR, PagedOCRResult
from common.sidecar import read_sidecar
from common.sidecar import write_sidecar


class NativeTextEngine(OCREngineBase):
    dpi = 72
    available = True

    def __init__(self):
        self.calls = 0

    def process_pdf(self, path):
        with fitz.open(path) as document:
            return "\n\n".join(page.get_text().strip() for page in document)

    def process_pdf_structured(self, path):
        return [(self.process_pdf(path), 12)]

    def process_pdf_paged(self, path, page_map=None):
        self.calls += 1
        text = self.process_pdf(path)
        return PagedOCRResult(text, [PageOCR(1, 1, 0, 500, 250, paragraphs=[{
            "id": "p1", "text": text, "bbox": [40, 40, 460, 80],
        }])])


def native_document(tmp_path, text="Native layout preserves this complete document."):
    source = tmp_path / "source.pdf"
    with fitz.open() as document:
        page = document.new_page(width=500, height=250)
        page.insert_text((45, 55), text, fontsize=12)
        document.save(source)
    return source


def process_native(tmp_path, source, *, corrector=None, **options):
    processor = bp.BatchProcessor([], str(tmp_path / "out"), output_formats=["docx"], docx_format_level=3, spell_correction=False, **options)
    engine = NativeTextEngine()
    item = bp.PDFFile(source, source.name, tmp_path / "out" / "source")
    result = processor._process_one(0, engine, corrector, item)
    return result, item.dest_base.with_suffix(".docx"), engine, read_sidecar(item.dest_base)


def test_docx_levels_plain_lists_and_headings_have_distinct_effects(tmp_path):
    text = "TITLE\n\n• Alpha item.\n• Beta item.\n\n| Name | Value |\n| --- | --- |\n| A | 5 |"
    outputs = []
    for level in range(3):
        target = tmp_path / f"level{level}.docx"
        processor = bp.BatchProcessor([], str(tmp_path), docx_format_level=level)
        warning = processor._write_docx_at_level(text, None, target)
        assert not warning, warning
        outputs.append(Document(target))
    assert not outputs[0].tables
    assert "| Name | Value |" in "\n".join(p.text for p in outputs[0].paragraphs)
    assert len(outputs[1].tables) == len(outputs[2].tables) == 1
    assert any(p.style.name == "List Bullet" for p in outputs[1].paragraphs)
    assert not any(p.style.name.startswith("Heading") for p in outputs[1].paragraphs)
    assert any(p.style.name.startswith("Heading") for p in outputs[2].paragraphs)


def test_plain_docx_preserves_literal_markup_linebreaks_and_entities(tmp_path):
    text = "**literal** &lt;literal&gt;\nSecond line.\n\n| A | B |\n| --- | --- |\n| 1 | 2 |"
    target = tmp_path / "plain.docx"
    docx_writer.write_plain(text, target)
    assert docx_writer.extract_docx_text(target) == text


def test_sized_docx_detects_heading_in_a_two_paragraph_document(tmp_path):
    target = tmp_path / "sized.docx"
    docx_writer.write_with_sizes([("Title", 24), ("Ordinary body words.", 12)], target)
    document = Document(target)
    assert document.paragraphs[0].style.name == "Heading 1"
    assert document.paragraphs[1].style.name == "Normal"


@pytest.mark.parametrize("actual, expected", [
    ("Wrong words", "Correct words"),
    ("One two", "One two three"),
    ("One two secret", "One two"),
    ("two One", "One two"),
    ("Amount 1,5", "Amount 1.5"),
    ("Romania", "România"),
    ("One word", "One <private> word"),
])
def test_docx_fidelity_rejects_changed_missing_extra_or_reordered_content(actual, expected):
    assert not docx_writer.text_matches_expected(actual, expected)


def test_level3_native_layout_runs_without_hidden_environment_gate(tmp_path, monkeypatch):
    pytest.importorskip("pdf2docx")
    monkeypatch.delenv("BATCHOCR_DOCX_ENABLE_PDF2DOCX", raising=False)
    source = native_document(tmp_path)
    result, target, engine, sidecar = process_native(tmp_path, source)
    assert result.status == bp.Status.COMPLETED, result.error
    assert not result.error
    assert engine.calls == 1 and sidecar
    assert sidecar["export_settings"]["docx"]["level"] == 3
    assert Document(target).sections[0].page_width.pt == pytest.approx(500, abs=1)


def test_level3_retains_spell_and_diacritics_changes(tmp_path, monkeypatch):
    pytest.importorskip("pdf2docx")
    source = native_document(tmp_path, "Romania has teh complete document.")
    monkeypatch.setattr(bp, "restore_romanian_diacritics", lambda text: text.replace("Romania", "România"))
    corrector = types.SimpleNamespace(available=True, correct_text=lambda text: text.replace("teh", "the"))
    result, target, engine, sidecar = process_native(tmp_path, source, corrector=corrector, restore_diacritics=True)
    text = docx_writer.extract_docx_text(target)
    assert result.status == bp.Status.COMPLETED, result.error
    assert "România has the complete document." in text
    assert "formatul sigur" in result.error
    assert engine.calls == 1 and "România has the" in sidecar["full_text"]


@pytest.mark.parametrize("options", [
    {"anonymize_options": {"enabled": True, "email": True, "name": False}},
    {"exclude_header_footer": True},
    {"remove_detected_header_footer": True},
])
def test_level3_does_not_bypass_redactions_or_header_exclusion(tmp_path, monkeypatch, options):
    source = native_document(tmp_path, "Contact private@example.com for this document.")
    monkeypatch.setattr(docx_writer, "write_high_fidelity", lambda *a, **k: pytest.fail("Native source conversion would bypass selected filtering"))
    result, target, engine, _ = process_native(tmp_path, source, **options)
    assert result.status == bp.Status.COMPLETED, result.error
    assert "formatul sigur" in result.error and engine.calls == 1
    if "anonymize_options" in options:
        assert "private@example.com" not in docx_writer.extract_docx_text(target)


def test_failed_native_conversion_closes_pdf_and_preserves_previous_docx(tmp_path, monkeypatch):
    closed = []
    class Converter:
        def __init__(self, path):
            pass
        def convert(self, path):
            raise RuntimeError("conversion failed")
        def close(self):
            closed.append(True)
    monkeypatch.setitem(sys.modules, "pdf2docx", types.SimpleNamespace(Converter=Converter))
    target = tmp_path / "previous.docx"
    target.write_bytes(b"previous contents")
    assert not docx_writer.write_high_fidelity("source.pdf", target)
    assert closed == [True]
    assert target.read_bytes() == b"previous contents"


def test_html_embedded_table_preserves_escaped_pipe_paths_and_following_text():
    source = "Before table.\n| Name | Location |\n| --- | --- |\n| A \\| B | C:\\Temp\\ |\nAfter table."
    rendered = html_writer.text_to_html(source)
    table = ET.fromstring(rendered[rendered.index("<table>"):rendered.index("</table>") + len("</table>")])
    assert [cell.text for cell in table.findall(".//td")] == ["A | B", "C:\\Temp\\"]
    assert "<p>Before table.</p>" in rendered and "<p>After table.</p>" in rendered
    assert split_markdown_row("| A \\| B | C:\\Temp\\ |") == ["A | B", "C:\\Temp\\"]


def test_structured_json_keeps_word_only_page_geometry_and_confidence(tmp_path):
    paged = PagedOCRResult("Word only", [PageOCR(1, 1, 0, 100, 100, words=[{
        "text": "Word only", "bbox": [1, 2, 30, 15], "conf": 0.87,
    }])])
    target = md_json_writer.write_structured_json(paged.text, tmp_path / "out.structured.json", paged=paged)
    payload = json.loads(target.read_text(encoding="utf-8"))
    assert payload["pages"][0]["words"] == [{"text": "Word only", "bbox": [1, 2, 30, 15], "conf": 0.87}]


def test_edited_docx_preserves_explicit_plain_export_choice(tmp_path):
    from common.api import Api
    source = tmp_path / "scan.pdf"
    source.touch()
    base = source.with_suffix("")
    docx_writer.write_plain("Old text", base.with_suffix(".docx"))
    write_sidecar(base, {
        "source_path": str(source), "dpi": 72, "export_settings": {"docx": {"level": 0}},
        "pages": [{"page": 1, "original_page": 1, "width_px": 100, "height_px": 100,
                   "paragraphs": [{"id": "p1", "text": "Old text", "bbox": [1, 2, 50, 20]}]}],
    })
    text = "| Name | Value |\n| --- | --- |\n| A | 5 |"
    result = Api().save_ocr_corrections(str(source), "", [{"page": 1, "paragraphs": [{"id": "p1", "text": text}]}])
    assert result["ok"], result
    output = Document(base.with_suffix(".docx"))
    assert not output.tables
    assert docx_writer.extract_docx_text(base.with_suffix(".docx")) == text


def test_rich_docx_does_not_restore_stale_html_text(tmp_path):
    target = tmp_path / "rich.docx"
    docx_writer.write_rich_paragraphs([{"text": "Corrected text", "html": "<b>Old private text</b>", "format": {"style": "heading1"}}], target)
    assert docx_writer.extract_docx_text(target) == "Corrected text"


def test_edited_html_keeps_safe_rich_formatting_and_corrected_text(tmp_path):
    from common.api import Api
    source = tmp_path / "scan.pdf"
    source.touch()
    base = source.with_suffix("")
    (tmp_path / "scan.html").write_text("old", encoding="utf-8")
    write_sidecar(base, {"source_path": str(source), "dpi": 72, "pages": [{
        "page": 1, "original_page": 1, "width_px": 100, "height_px": 100,
        "paragraphs": [{"id": "p1", "text": "Old text", "bbox": [1, 2, 50, 20]}],
    }]})
    result = Api().save_ocr_corrections(str(source), "", [{"page": 1, "paragraphs": [{
        "id": "p1", "text": "Edited text", "html": "<b>Edited</b> text",
        "format": {"style": "heading2", "align": "center", "fontSize": "16pt"},
    }]}])
    assert result["ok"], result
    rendered = (tmp_path / "scan.html").read_text(encoding="utf-8")
    assert "<strong>Edited</strong> text" in rendered
    assert '<h2 style="text-align:center;text-align-last:center;font-size:16pt">' in rendered
    assert "Old text" not in rendered


def test_rich_html_does_not_execute_markup_or_restore_stale_text():
    rendered = html_writer.text_to_html("Safe text", paragraphs=[{
        "text": "Safe text", "html": '<img src=x onerror="alert(1)"><b>Stale secret</b>',
        "format": {"fontSize": '12pt; background:url(javascript:alert(1))'},
    }])
    assert "Safe text" in rendered
    assert "Stale secret" not in rendered
    assert "onerror" not in rendered and "javascript" not in rendered and "<img" not in rendered
