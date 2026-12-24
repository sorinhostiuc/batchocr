import json
import threading
from pathlib import Path

import fitz
import pytest
from PIL import Image

from common import api as api_module
from common.api import Api, _sanitize_rich_html
from common.sidecar import read_sidecar, write_sidecar


@pytest.fixture(autouse=True)
def isolated_data(tmp_path, monkeypatch):
    monkeypatch.setenv("BATCHOCR_DATA_DIR", str(tmp_path / "state"))
    from common import job_history
    monkeypatch.setattr(job_history, "ACTIVE_JOB_PATH", tmp_path / "active.json")
    monkeypatch.setattr(job_history, "HISTORY_PATH", tmp_path / "history.json")


def seed_sidecar(tmp_path, **extra):
    src = tmp_path / "report.v1.pdf"
    base = src.with_suffix("")
    payload = {
        "source_path": str(src), "dpi": 100,
        "pages": [{"page": 1, "original_page": 1, "width_px": 100,
                   "height_px": 100, "paragraphs": [
                       {"id": "a", "text": "first", "bbox": [1, 2, 30, 12]},
                       {"id": "b", "text": "second", "bbox": [1, 20, 30, 30]},
                   ], "words": []}],
    }
    payload.update(extra)
    write_sidecar(base, payload)
    return src, base


def test_dotted_names_and_new_output_formats(tmp_path):
    src = tmp_path / "report.v1.pdf"
    for suffix in (".txt", ".md", ".structured.json"):
        src.with_name("report.v1" + suffix).write_text("content", encoding="utf-8")
    api = Api()
    outputs = api.list_output_files(str(src))
    assert outputs["txt"] and outputs["md"] and outputs["json"]
    assert api.load_output_text(str(src))["text"] == "content"


def test_inline_html_drops_unquoted_handlers_and_preserves_literal_tokens():
    sanitized = _sanitize_rich_html('<span onmouseover=alert(1) style="position:fixed">@@RICH0@@ &amp; <b>bold</b></span>')
    assert sanitized == '<span>@@RICH0@@ &amp; <b>bold</b></span>'


def test_editor_css_emphasis_survives_sanitization():
    html = '<span style="font-weight: bold; font-style: italic; text-decoration: underline; font-size: 18px; position:fixed" onclick=evil()>formatted</span>'
    assert _sanitize_rich_html(html) == '<span style="font-weight: bold; font-style: italic; text-decoration: underline; font-size: 18px">formatted</span>'


def test_full_page_replacement_supports_merge_split_and_delete(tmp_path):
    src, base = seed_sidecar(tmp_path)
    api = Api()
    result = api.save_ocr_corrections(str(src), pages=[{
        "page": 1, "replace_paragraphs": True, "paragraphs": [
            {"id": "a", "text": "merged"}, {"id": "new", "text": "split", "bbox": [0, 40, 40, 50]},
        ],
    }])
    assert result["ok"]
    paragraphs = read_sidecar(base)["pages"][0]["paragraphs"]
    assert [p["text"] for p in paragraphs] == ["merged", "split"]
    assert paragraphs[0]["bbox"] == [1, 2, 30, 12]
    assert api.save_ocr_corrections(str(src), pages=[{"page": 1, "replace_paragraphs": True, "paragraphs": []}])["ok"]
    assert read_sidecar(base)["pages"][0]["paragraphs"] == []


def test_corrected_json_retains_pages_and_geometry(tmp_path):
    src, base = seed_sidecar(tmp_path)
    target = base.with_name(base.name + ".structured.json")
    target.write_text("{}", encoding="utf-8")
    result = Api().save_ocr_corrections(str(src), pages=[{"page": 1, "paragraphs": [{"id": "a", "text": "corrected"}]}])
    assert result["ok"]
    data = json.loads(target.read_text(encoding="utf-8"))
    assert data["pages"][0]["paragraphs"][0]["text"] == "corrected"
    assert data["pages"][0]["paragraphs"][0]["bbox"] == [1, 2, 30, 12]


@pytest.mark.parametrize("paragraph_id", ["a", "new_split"])
def test_editor_replacement_recomputes_layout_geometry(tmp_path, paragraph_id):
    src, base = seed_sidecar(tmp_path)
    sidecar = read_sidecar(base)
    page = sidecar["pages"][0]
    page.update(height_px=200, layout_width_px=100, layout_height_px=200,
                source_to_layout=[[-1, 0, 100], [0, -1, 200], [0, 0, 1]])
    page["paragraphs"][0].update(layout_bbox=[69, 186, 30, 12],
                                  bbox_quad=[[1, 2], [31, 2], [31, 14], [1, 14]])
    write_sidecar(base, sidecar)
    target = base.with_name(base.name + ".structured.json")
    target.write_text("{}", encoding="utf-8")
    result = Api().save_ocr_corrections(str(src), pages=[{
        "page": 1, "replace_paragraphs": True,
        "paragraphs": [{"id": paragraph_id, "text": "edited", "bbox": [10, 20, 60, 100]}],
    }])
    assert result["ok"]
    para = read_sidecar(base)["pages"][0]["paragraphs"][0]
    assert para["bbox"] == [10, 20, 60, 100]
    assert para["layout_bbox"] == [30, 80, 60, 100]
    assert "bbox_quad" not in para
    exported = json.loads(target.read_text(encoding="utf-8"))
    assert exported["pages"][0]["paragraphs"][0]["layout_bbox"] == [30, 80, 60, 100]


def test_export_failure_is_reported_and_identical_retry_regenerates(tmp_path, monkeypatch):
    from common import md_json_writer
    src, base = seed_sidecar(tmp_path)
    target = base.with_name(base.name + ".structured.json")
    target.write_text("{}", encoding="utf-8")
    real_writer = md_json_writer.write_structured_json
    def fail(*args, **kwargs):
        raise OSError("disk full")
    monkeypatch.setattr(md_json_writer, "write_structured_json", fail)
    pages = [{"page": 1, "paragraphs": [{"id": "a", "text": "corrected"}]}]
    api = Api()
    result = api.save_ocr_corrections(str(src), pages=pages)
    assert not result["ok"] and result["saved"]
    assert "disk full" in result["errors"]["json"]
    monkeypatch.setattr(md_json_writer, "write_structured_json", real_writer)
    assert api.save_ocr_corrections(str(src), pages=pages)["ok"]
    assert "corrected" in target.read_text(encoding="utf-8")


def test_second_start_rejected_while_first_is_initializing(tmp_path, monkeypatch):
    entered, release = threading.Event(), threading.Event()
    class BlockingProcessor:
        def __init__(self, **kwargs):
            entered.set()
            assert release.wait(3)
        def run_in_thread(self):
            pass
    monkeypatch.setattr(api_module, "BatchProcessor", BlockingProcessor)
    api = Api()
    monkeypatch.setattr(api, "_drain_queue", lambda: None)
    first = threading.Thread(target=lambda: api.start_processing([], "", False))
    first.start()
    assert entered.wait(3)
    try:
        second = api.start_processing([], "", False)
        assert second["ok"] is False
    finally:
        release.set()
        first.join(3)


def test_failed_constructor_releases_processing_reservation(monkeypatch):
    def fail(**kwargs):
        raise ValueError("invalid settings")
    monkeypatch.setattr(api_module, "BatchProcessor", fail)
    api = Api()
    result = api.start_processing([], "", False)
    assert not result["ok"] and "invalid settings" in result["error"]
    assert api.get_status()["phase"] == "complete"
    assert api.get_active_job() is None


def test_cancel_during_initialization_reaches_new_processor(monkeypatch):
    entered, release = threading.Event(), threading.Event()
    observed = []
    class Processor:
        def __init__(self, **kwargs):
            self.cancelled = False
            entered.set()
            assert release.wait(3)
        def cancel(self):
            self.cancelled = True
        def run_in_thread(self):
            observed.append(self.cancelled)
    monkeypatch.setattr(api_module, "BatchProcessor", Processor)
    api = Api()
    monkeypatch.setattr(api, "_drain_queue", lambda: None)
    starter = threading.Thread(target=lambda: api.start_processing([], "", False))
    starter.start()
    assert entered.wait(3)
    try:
        api.cancel_processing()
    finally:
        release.set()
        starter.join(3)
    assert observed == [True]


@pytest.mark.parametrize("extension", ["pdf", "png"])
@pytest.mark.parametrize("page", [0, 2])
def test_preview_rejects_out_of_range_pages(tmp_path, extension, page):
    from common.preview_service import render_page_image
    src = tmp_path / f"source.{extension}"
    if extension == "pdf":
        with fitz.open() as doc:
            doc.new_page(width=100, height=100)
            doc.save(src)
    else:
        Image.new("RGB", (100, 100), "white").save(src)
    with pytest.raises(ValueError):
        render_page_image(str(src), page)


def test_preview_respects_named_denoise_level(tmp_path, monkeypatch):
    from common import preview_service
    src = tmp_path / "image.png"
    Image.new("RGB", (20, 20), "white").save(src)
    captured = {}
    def process(image, **kwargs):
        captured.update(kwargs)
        return image.copy()
    monkeypatch.setattr(preview_service, "preprocess_for_ocr", process)
    preview_service.render_preprocessing_preview(str(src), preprocessing_options={"denoiseLevel": "strong"})
    assert captured["denoise_level"] == 22


def test_pdf_corrections_preserve_page_selection_rotation_and_options(tmp_path, monkeypatch):
    from common import searchable_pdf
    src, base = seed_sidecar(tmp_path, export_settings={"pdf": {
        "mode": "pdfa", "text_policy": "ocr", "optimize": "small",
        "visual_redaction": True,
    }}, source_transform={"included_pages": [2], "rotations": {"2": 90}},
        pdf_redaction_regions={"1": [[1, 2, 30, 12]]})
    with fitz.open() as doc:
        doc.new_page(width=100, height=200)
        doc.new_page(width=100, height=200)
        doc.save(src)
    payload = read_sidecar(base)
    st = src.stat()
    payload["source_signature"] = {"size": st.st_size, "mtime_ns": st.st_mtime_ns}
    write_sidecar(base, payload)
    target = searchable_pdf.output_path_for(base)
    target.write_bytes(b"existing protected PDF")
    captured = {}
    def writer(source, dest, paged, dpi, **kwargs):
        with fitz.open(source) as doc:
            captured["page_count"] = doc.page_count
            captured["rotation"] = doc[0].rotation
        captured.update(kwargs)
    monkeypatch.setattr(searchable_pdf, "write_searchable_pdf", writer)
    result = Api().save_ocr_corrections(str(src), pages=[{"page": 1, "paragraphs": [{"id": "a", "text": "edited"}]}])
    assert result["ok"], result
    assert captured["page_count"] == 1 and captured["rotation"] == 90
    assert captured["pdf_mode"] == "pdfa" and captured["visual_redaction"]
    assert captured["text_policy"] == "force_ocr"
    assert captured["redaction_regions"] == {1: [[1, 2, 30, 12]]}


def test_pdf_without_export_metadata_is_not_unsafely_replaced(tmp_path):
    from common.searchable_pdf import output_path_for
    src, base = seed_sidecar(tmp_path)
    pdf = output_path_for(base)
    pdf.write_bytes(b"protected existing content")
    result = Api().save_ocr_corrections(str(src), pages=[{"page": 1, "paragraphs": [{"id": "a", "text": "edited"}]}])
    assert not result["ok"] and result["saved"]
    assert "pdf" in result["errors"]
    assert pdf.read_bytes() == b"protected existing content"


def test_corrected_pdf_from_tiff_preserves_selected_frame_rotation_and_dpi(tmp_path):
    from common.searchable_pdf import output_path_for

    source = tmp_path / "scan.tiff"
    first = Image.new("RGB", (240, 120), "red")
    second = Image.new("RGB", (240, 120), "white")
    second.putpixel((0, 0), (0, 0, 255))
    first.save(source, save_all=True, append_images=[second])
    base = source.with_suffix("")
    st = source.stat()
    write_sidecar(base, {
        "source_path": str(source), "source_signature": {"size": st.st_size, "mtime_ns": st.st_mtime_ns},
        "dpi": 240,
        "source_transform": {"included_pages": [2], "rotations": {"2": 90}},
        "export_settings": {"pdf": {"mode": "searchable", "optimize": "standard", "visual_redaction": False}},
        "pages": [{"page": 1, "original_page": 2, "width_px": 120, "height_px": 240,
                   "paragraphs": [{"id": "a", "text": "old", "bbox": [10, 20, 80, 25]}], "words": []}],
    })
    target = output_path_for(base)
    target.write_bytes(b"old PDF")
    result = Api().save_ocr_corrections(str(source), pages=[{
        "page": 1, "paragraphs": [{"id": "a", "text": "edited"}],
    }])
    assert result["ok"], result
    with fitz.open(target) as document:
        assert document.page_count == 1
        assert document[0].rect.width == pytest.approx(36)
        assert document[0].rect.height == pytest.approx(72)
        assert "edited" in document[0].get_text()
        pixmap = document[0].get_pixmap()
        assert pixmap.pixel(15, 15) == (255, 255, 255)


def test_job_retry_preserves_page_selection_and_rotations(monkeypatch):
    api = Api()
    captured = {}
    def start(**kwargs):
        captured.update(kwargs)
        return {"ok": True}
    monkeypatch.setattr(api, "start_processing", start)
    preview = {"a.pdf": {"excludedPages": [1], "rotations": {"2": 90}}}
    api._start_from_job({"settings": {"previewState": preview}}, ["a.pdf"])
    assert captured["preview_state"] == preview


def test_docling_model_prefetch_calls_downloader(monkeypatch):
    import sys
    import types
    from common.main import download_models
    captured = {}
    def fetch(*, with_layout=True, with_tableformer=True, with_code_formula=True, with_rapidocr=True):
        captured.update({key: value for key, value in locals().items() if key.startswith("with_")})
    module = types.ModuleType("docling.utils.model_downloader")
    module.download_models = fetch
    monkeypatch.setitem(sys.modules, "docling.utils.model_downloader", module)
    assert download_models("docling") == 0
    assert captured == {"with_layout": True, "with_tableformer": True, "with_code_formula": False, "with_rapidocr": False}


def test_hot_folder_only_marks_successful_original_signatures(tmp_path, monkeypatch):
    api = Api()
    paths = [str(tmp_path / name) for name in ("good.pdf", "failed.pdf", "pending.pdf")]
    monkeypatch.setattr(api_module, "_hot_load_state", lambda: {})
    monkeypatch.setattr(api_module, "_hot_load_config", lambda: {"enabled": True, "interval": 3})
    monkeypatch.setattr(api_module, "_hot_discover_ready_files", lambda *_: paths)
    monkeypatch.setattr(api_module, "_hot_signature", lambda p: "original")
    def start(*args):
        api._phase = "complete"
        api._file_paths = paths
        api._file_statuses = [{"status": name} for name in ("completed", "failed", "pending")]
        return {"ok": True}
    captured = {}
    def mark(paths, state, signatures=None):
        captured.update(paths=paths, signatures=signatures)
        api._hot_stop.set()
    monkeypatch.setattr(api, "_start_hot_folder_batch", start)
    monkeypatch.setattr(api_module, "_hot_mark_processed", mark)
    api._hot_folder_loop()
    assert captured["paths"] == paths[:1]
    assert captured["signatures"] == {path: "original" for path in paths}


def test_hot_folder_batch_keeps_monitored_root_mapping(monkeypatch):
    api = Api()
    captured = {}
    monkeypatch.setattr(api, "start_processing", lambda **kwargs: captured.update(kwargs) or {"ok": True})
    api._start_hot_folder_batch({"folders": ["root"]}, ["root/sub/file.pdf"])
    assert captured["source_dirs"] == ["root"]
    assert captured["file_selection"] == ["root/sub/file.pdf"]


def test_fatal_error_after_discovery_records_failed_job(tmp_path):
    from common import job_history
    from common.batch_processor import MsgFilesDiscovered, MsgFileUpdate, MsgComplete, PDFFile, Status
    api = Api()
    api._current_job = {"id": "fatal-audit", "files": []}
    api._queue.put(MsgFilesDiscovered([PDFFile(tmp_path / "a.pdf", "a.pdf", tmp_path / "a")]))
    api._queue.put(MsgFileUpdate(-1, Status.FAILED, error="output collision"))
    api._queue.put(MsgComplete())
    api._drain_queue()
    assert job_history.find_job("fatal-audit")["status"] == "failed"
