"""Regression cases for data loss, export consistency and cancellation."""
from copy import deepcopy
import json
import os
from pathlib import Path

import fitz
import pytest

from common import batch_processor as bp, hot_folders, md_json_writer, searchable_pdf
from common.ocr_engines import OCREngineBase, PageOCR, PagedOCRResult
from common.sidecar import read_sidecar, write_sidecar
from common.anonymizer import _manual_boxes_for_page as text_manual_boxes


@pytest.fixture(autouse=True)
def isolated_error_log(tmp_path, monkeypatch):
    monkeypatch.setattr(bp, "_LOG_PATH", tmp_path / "errors.log")


class StaticEngine(OCREngineBase):
    dpi = 72
    available = True

    def __init__(self, text="Public text."):
        self.text = text
        self.calls = []
        self.on_ocr = None

    def process_pdf(self, pdf_path):
        return self.text

    def process_pdf_structured(self, pdf_path):
        return [(self.text, 12)]

    def process_pdf_paged(self, pdf_path, page_map=None):
        self.calls.append(pdf_path)
        if self.on_ocr:
            self.on_ocr()
        return PagedOCRResult(self.text, [PageOCR(
            page=1, original_page=(page_map or [1])[0], rotation_applied=0,
            width_px=300, height_px=200,
            paragraphs=[{"id": "p1", "text": self.text, "bbox": [10, 20, 250, 40]}],
            words=[{"text": self.text, "bbox": [10, 20, 250, 40], "para_id": "p1"}],
        )])


def make_pdf(path, pages=1):
    with fitz.open() as doc:
        for _ in range(pages):
            doc.new_page(width=300, height=200)
        doc.save(path)
    return path


def processor(tmp_path, **options):
    return bp.BatchProcessor([], str(tmp_path / "out"), spell_correction=False, **options)


def run_file(processor, tmp_path, engine=None, corrector=None):
    source = make_pdf(tmp_path / "source.pdf")
    item = bp.PDFFile(source, source.name, tmp_path / "out" / "source")
    engine = engine or StaticEngine()
    result = processor._process_one(0, engine, corrector, item)
    return result, item, engine


def test_dotted_input_stems_survive_all_output_extensions(tmp_path):
    item = bp.PDFFile(tmp_path / "report.v1.pdf", "report.v1.pdf", tmp_path / "report.v1")
    proc = processor(tmp_path, output_formats=list(bp.SUPPORTED_FORMATS))
    assert {path.name for path in proc._dest_paths_for(item)} == {
        "report.v1.txt", "report.v1.docx", "report.v1.searchable.pdf",
        "report.v1.html", "report.v1.md", "report.v1.structured.json",
    }


def test_discovery_deduplicates_overlapping_sources(tmp_path):
    source = tmp_path / "scan.pdf"
    source.touch()
    discovered = bp.discover_files([str(tmp_path), str(source), str(tmp_path / ".")], None)
    assert [item.path.resolve() for item in discovered] == [source.resolve()]


def test_discovery_excludes_nested_destination_and_generated_pdf(tmp_path):
    source = tmp_path / "source"
    source.mkdir()
    (source / "scan.pdf").touch()
    (source / "scan.searchable.pdf").touch()
    dest = source / "output"
    dest.mkdir()
    (dest / "another.pdf").touch()
    discovered = bp.discover_files([str(source)], str(dest))
    assert [item.path.name for item in discovered] == ["scan.pdf"]


@pytest.mark.parametrize("homonymous_folders", [False, True])
def test_discovery_rejects_distinct_inputs_with_same_destination(tmp_path, homonymous_folders):
    if homonymous_folders:
        sources = [tmp_path / "first" / "scans", tmp_path / "second" / "scans"]
        for folder in sources:
            folder.mkdir(parents=True)
            (folder / "a.pdf").touch()
    else:
        sources = [tmp_path / "scans"]
        sources[0].mkdir()
        (sources[0] / "a.pdf").touch()
        (sources[0] / "a.png").touch()
    with pytest.raises(ValueError, match="destina"):
        bp.discover_files([str(p) for p in sources], str(tmp_path / "out"))


@pytest.mark.parametrize("blank_split", [False, True])
def test_split_part_collision_is_rejected_before_any_output(tmp_path, monkeypatch, blank_split):
    source = tmp_path / "scans"
    source.mkdir()
    make_pdf(source / "a.pdf", pages=2)
    make_pdf(source / "a_part01.pdf", pages=1)
    options = {"split_on_blank_pages": True} if blank_split else {"split_ranges": "1;2"}
    if blank_split:
        monkeypatch.setattr(bp, "_blank_page_split_ranges", lambda path: [[1], [2]] if path.name == "a.pdf" else [[1]])
    proc = bp.BatchProcessor(
        [str(source)], str(tmp_path / "out"), spell_correction=False,
        preprocessing_options=options, overwrite=True, max_workers=1,
    )
    engine = StaticEngine()
    monkeypatch.setattr(bp, "get_engine", lambda *a, **k: engine)
    proc._run()
    updates = list(proc.queue.queue)
    failures = [msg for msg in updates if isinstance(msg, bp.MsgFileUpdate) and msg.status == bp.Status.FAILED]
    assert failures and "destina" in failures[0].error
    assert engine.calls == []
    assert list((tmp_path / "out").rglob("*.txt")) == []


def test_failed_page_selection_never_falls_back_to_full_document(tmp_path, monkeypatch):
    source = make_pdf(tmp_path / "source.pdf", pages=3)
    item = bp.PDFFile(source, source.name, tmp_path / "out" / "source")
    proc = processor(tmp_path, preview_state={str(source): {"included_pages": [2]}})
    engine = StaticEngine()
    monkeypatch.setattr(bp, "_build_working_pdf", lambda *a, **k: (_ for _ in ()).throw(ValueError("selection failure")))
    result = proc._process_one(0, engine, None, item)
    assert result.status == bp.Status.FAILED
    assert engine.calls == []
    assert not (tmp_path / "out" / "source.txt").exists()


def test_empty_page_selection_does_not_process_source(tmp_path):
    source = make_pdf(tmp_path / "source.pdf")
    proc = processor(tmp_path, preview_state={str(source): {"included_pages": []}})
    item = bp.PDFFile(source, source.name, tmp_path / "out" / "source")
    engine = StaticEngine()
    result = proc._process_one(0, engine, None, item)
    assert result.status == bp.Status.EMPTY
    assert engine.calls == []


def test_cancel_during_ocr_does_not_publish_outputs(tmp_path):
    proc = processor(tmp_path)
    engine = StaticEngine()
    engine.on_ocr = proc.cancel
    result, item, _ = run_file(proc, tmp_path, engine)
    assert result.status == bp.Status.PENDING
    assert not (item.dest_base.parent / "source.txt").exists()


def test_source_changed_during_ocr_does_not_publish_stale_result(tmp_path):
    proc = processor(tmp_path)
    engine = StaticEngine()
    engine.on_ocr = lambda: (tmp_path / "source.pdf").write_bytes(b"new source contents")
    result, item, _ = run_file(proc, tmp_path, engine)
    assert result.status == bp.Status.FAILED
    assert "s-a modificat" in result.error
    assert not (item.dest_base.parent / "source.txt").exists()


def test_missing_format_does_not_overwrite_existing_output(tmp_path):
    proc = processor(tmp_path, output_formats=["txt", "html"], overwrite=False)
    dest = tmp_path / "out"
    dest.mkdir()
    (dest / "source.txt").write_text("Manually corrected", encoding="utf-8")
    result, _, _ = run_file(proc, tmp_path)
    assert result.status == bp.Status.COMPLETED
    assert (dest / "source.txt").read_text(encoding="utf-8") == "Manually corrected"
    assert (dest / "source.html").is_file()


def test_missing_format_preserves_manually_corrected_sidecar(tmp_path):
    proc = processor(tmp_path, output_formats=["txt", "html"], overwrite=False)
    base = tmp_path / "out" / "source"
    existing = {"pages": [{"page": 1, "paragraphs": [{"id": "p1", "text": "Manual correction"}]}]}
    write_sidecar(base, existing)
    result, _, _ = run_file(proc, tmp_path)
    assert result.status == bp.Status.COMPLETED
    assert read_sidecar(base) == existing


def test_anonymization_covers_markdown_table_cells(tmp_path):
    text = "| Email | Name |\n| --- | --- |\n| private@example.com | Public |"
    proc = processor(tmp_path, output_formats=["txt", "html", "md", "json"], anonymize_options={"enabled": True, "email": True, "name": False})
    result, item, _ = run_file(proc, tmp_path, StaticEngine(text))
    assert result.status == bp.Status.COMPLETED
    for path in proc._dest_paths_for(item):
        assert "private@example.com" not in path.read_text(encoding="utf-8"), path
    assert "private@example.com" not in json.dumps(read_sidecar(item.dest_base))


def test_spelling_corrections_reach_markdown_json_and_preview(tmp_path):
    class Corrector:
        available = True

        def correct_text(self, text):
            return text.replace("greșitt", "corect")

    proc = processor(tmp_path, output_formats=["txt", "md", "json"])
    result, item, _ = run_file(proc, tmp_path, StaticEngine("Text greșitt."), Corrector())
    assert result.status == bp.Status.COMPLETED
    for path in proc._dest_paths_for(item):
        assert "greșitt" not in path.read_text(encoding="utf-8"), path
        assert "corect" in path.read_text(encoding="utf-8"), path
    assert "greșitt" not in json.dumps(read_sidecar(item.dest_base), ensure_ascii=False)


def test_markdown_keeps_word_only_pages(tmp_path):
    paged = PagedOCRResult("First page.\n\nSecond page.", [
        PageOCR(1, 1, 0, 100, 100, paragraphs=[{"text": "First page."}]),
        PageOCR(2, 2, 0, 100, 100, words=[{"text": "Second page.", "bbox": [0, 0, 90, 20]}]),
    ])
    target = tmp_path / "document.md"
    md_json_writer.write_markdown(paged.text, target, paged=paged)
    assert "Second page." in target.read_text(encoding="utf-8")


@pytest.mark.parametrize("split_lines", [False, True])
def test_contextual_diacritics_are_identical_in_text_json_and_pdf(tmp_path, monkeypatch, split_lines):
    monkeypatch.setenv("BATCHOCR_DIACRITICS_BUILTIN", "1")

    class WordEngine(StaticEngine):
        def process_pdf_paged(self, pdf_path, page_map=None):
            result = super().process_pdf_paged(pdf_path, page_map)
            result.pages[0].words = [
                {"text": word, "bbox": [10 + index * 20, 20, 18, 14], "para_id": "p1"}
                for index, word in enumerate(self.text.split())
            ]
            if split_lines:
                result.pages[0].paragraphs = [
                    {"id": "p1", "text": "va", "bbox": [10, 20, 30, 14]},
                    {"id": "p2", "text": "rugam sa veniti la si@example.com", "bbox": [10, 50, 250, 40]},
                ]
            return result

    text = "va rugam sa veniti la si@example.com"
    proc = processor(tmp_path, output_formats=["txt", "json", "pdf"], restore_diacritics=True)
    result, item, _ = run_file(proc, tmp_path, WordEngine(text))
    assert result.status == bp.Status.COMPLETED, result.error
    expected = "vă rugăm să veniți la si@example.com"
    assert item.dest_base.with_suffix(".txt").read_text(encoding="utf-8").strip() == expected
    structured = json.loads(md_json_writer.json_output_path_for(item.dest_base).read_text(encoding="utf-8"))
    assert " ".join(p["text"] for p in structured["pages"][0]["paragraphs"]) == expected
    assert not structured["pages"][0]["words"]
    with fitz.open(searchable_pdf.output_path_for(item.dest_base)) as document:
        assert " ".join(document[0].get_text().split()) == expected


def test_manual_replacement_label_is_literal_text():
    from common.anonymizer import anonymize_paged_result

    label = r"Persoana\1"
    source = "Ion Popescu"
    assert bp._apply_manual_labels(source, {source: label}) == label
    paged = PagedOCRResult(source, [PageOCR(1, 1, 0, 100, 100, paragraphs=[{"text": source}])])
    options = dict.fromkeys(("name", "cnp", "email", "phone", "address", "id_series"), False)
    options["enabled"] = True
    result = anonymize_paged_result(paged, options, {source: label})
    assert result.text == result.pages[0].paragraphs[0]["text"] == label


def test_pdfa_conversion_failure_preserves_previous_file(tmp_path, monkeypatch):
    target = tmp_path / "out.pdf"
    target.write_bytes(b"previous file")
    monkeypatch.setattr(searchable_pdf, "_convert_to_pdfa", lambda *a: (False, "missing converter"))
    with fitz.open() as doc:
        doc.new_page()
        with pytest.raises(RuntimeError, match="PDF/A"):
            searchable_pdf._finalize_pdf(doc, target, "pdfa", "standard")
    assert target.read_bytes() == b"previous file"


def test_hot_folder_signature_detects_same_size_rewrite_within_second(tmp_path):
    path = tmp_path / "scan.pdf"
    path.write_bytes(b"one")
    stamp = 1_800_000_000_100_000_000
    os.utime(path, ns=(stamp, stamp))
    first = hot_folders.signature(path)
    path.write_bytes(b"two")
    os.utime(path, ns=(stamp + 100_000_000, stamp + 100_000_000))
    assert hot_folders.signature(path) != first


def test_disabling_hot_folders_retains_configured_paths(tmp_path, monkeypatch):
    monkeypatch.setattr(hot_folders, "CONFIG_PATH", tmp_path / "hot.json")
    config = hot_folders.save_config({"enabled": False, "folders": [str(tmp_path)]})
    assert config["folders"] == [str(tmp_path)]


@pytest.mark.parametrize("lookup", [text_manual_boxes, searchable_pdf._manual_boxes_for_page])
def test_selected_page_never_inherits_manual_boxes_from_different_source_page(lookup):
    page = PageOCR(1, 3, 0, 300, 200)
    boxes = {"1": [{"x": 10, "y": 10, "w": 30, "h": 10}]}
    assert lookup(boxes, page) == []


def test_hot_folder_completion_retains_signature_from_job_start(tmp_path, monkeypatch):
    monkeypatch.setattr(hot_folders, "STATE_PATH", tmp_path / "state.json")
    source = tmp_path / "source.pdf"
    source.write_bytes(b"initial")
    snapshots = {str(source): hot_folders.signature(source)}
    source.write_bytes(b"changed during OCR")
    state = {"processed": {}}
    hot_folders.mark_processed([str(source)], state, signatures=snapshots)
    assert state["processed"][str(source)] == snapshots[str(source)]
    assert state["processed"][str(source)] != hot_folders.signature(source)


def test_sidecar_records_original_selection_rotations_and_pdf_settings(tmp_path):
    source = make_pdf(tmp_path / "source.pdf", pages=3)
    proc = processor(
        tmp_path, preview_state={str(source): {"included_pages": [3], "rotations": {"3": 90}}},
        pdf_output_mode="pdfa", pdf_text_policy="redo_ocr", pdf_optimize="strong",
    )
    item = bp.PDFFile(source, source.name, tmp_path / "out" / "source")
    result = proc._process_one(0, StaticEngine(), None, item)
    assert result.status == bp.Status.COMPLETED
    payload = read_sidecar(item.dest_base)
    assert payload["source_transform"] == {"included_pages": [3], "rotations": {"3": 90}}
    assert payload["pages"][0]["original_page"] == 3
    assert payload["source_signature"] == {"size": source.stat().st_size, "mtime_ns": source.stat().st_mtime_ns}
    assert payload["export_settings"]["pdf"] == {
        "mode": "pdfa", "text_policy": "redo_ocr", "optimize": "strong", "visual_redaction": False,
    }


def test_repeated_header_removal_reaches_structured_pages():
    pages = [PageOCR(i, i, 0, 300, 1000, paragraphs=[
        {"id": "header", "text": "REPEATED HEADER", "bbox": [10, 5, 200, 20]},
        {"id": "body", "text": f"Body text {i}.", "bbox": [10, 300, 200, 20]},
    ], words=[{"text": "REPEATED HEADER", "bbox": [10, 5, 200, 20]}]) for i in (1, 2, 3)]
    paged = PagedOCRResult("\n".join(p["text"] for page in pages for p in page.paragraphs), pages)
    text, _ = bp._annotate_repeated_header_footer(paged, remove=True)
    assert "REPEATED HEADER" not in text
    assert "REPEATED HEADER" not in json.dumps(paged.to_json("test", "test.pdf", 72))


def test_transformed_geometry_refuses_visual_redaction_before_publishing(tmp_path):
    source = make_pdf(tmp_path / "source.pdf")
    paged = StaticEngine().process_pdf_paged(str(source))
    paged.pages[0].geometry_transformed = True
    destination = tmp_path / "redacted.pdf"
    with pytest.raises(searchable_pdf.VisualRedactionError, match="coordonate modificate"):
        searchable_pdf.build_visual_redaction_plan(paged, {"enabled": True})
    with pytest.raises(searchable_pdf.VisualRedactionError, match="coordonate modificate"):
        searchable_pdf.write_searchable_pdf(str(source), destination, paged, 72, visual_redaction=True, redaction_regions={})
    assert not destination.exists()


def test_pdf_save_failure_preserves_previous_output(tmp_path, monkeypatch):
    destination = tmp_path / "existing.pdf"
    destination.write_bytes(b"original")

    class BrokenDocument:
        def save(self, filename, **kwargs):
            Path(filename).write_bytes(b"partial")
            raise OSError("disk full")

    with pytest.raises(OSError, match="disk full"):
        searchable_pdf._save_pdf(BrokenDocument(), destination, "standard")
    assert destination.read_bytes() == b"original"
    assert list(tmp_path.iterdir()) == [destination]
