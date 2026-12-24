"""Behavioral regressions found during the v4 OCR audit."""
import threading

import numpy as np
import pytest
from PIL import Image

from common import ocr_engines as oe
from common.preprocessing import preprocess_for_ocr


@pytest.mark.parametrize("level,expected", [("light", 5), ("medium", 12), ("strong", 22), ("99", 30)])
def test_named_denoise_levels_are_preserved(level, expected):
    opts = oe.TesseractEngine._normalize_preprocessing_options({"denoise_level": level})
    assert opts["denoise_level"] == expected


@pytest.mark.parametrize("engine_cls", [oe.TesseractEngine, oe.RapidOCREngine, oe.OSNativeEngine])
def test_explicit_dpi_is_used_unless_options_override_it(engine_cls, monkeypatch):
    monkeypatch.setattr(oe, "find_tesseract", lambda: None)
    assert engine_cls(dpi=600).dpi == 600
    assert engine_cls(dpi=600, preprocessing_options={"dpi": 200}).dpi == 200


def _minimal_preprocess(image, **kwargs):
    return np.asarray(preprocess_for_ocr(
        image, deskew=False, binarize=False, denoise=False, auto_rotate=False, **kwargs,
    ))


def test_morph_open_removes_black_speckles_from_white_paper():
    arr = np.full((60, 60), 255, dtype=np.uint8)
    arr[10, 10] = 0
    arr[30:40, 30:40] = 0
    result = _minimal_preprocess(Image.fromarray(arr), morph_open=True, morph_open_kernel=3)
    assert result[10, 10] == 255
    assert result[35, 35] == 0


def test_morph_repair_connects_black_strokes_instead_of_erasing_them():
    arr = np.full((60, 60), 255, dtype=np.uint8)
    arr[20:40, 20:24] = 0
    arr[20:40, 25:29] = 0
    result = _minimal_preprocess(Image.fromarray(arr), morph_repair=True, morph_repair_kernel=3)
    assert result[30, 24] == 0
    assert np.count_nonzero(result < 128) >= np.count_nonzero(arr < 128)


def test_preprocessing_composites_transparent_png_on_white():
    image = Image.new("RGBA", (30, 30), (0, 0, 0, 0))
    image.putpixel((15, 15), (0, 0, 0, 255))
    result = _minimal_preprocess(image)
    assert result[0, 0] == 255
    assert result[15, 15] == 0


def test_page_pair_iterator_keeps_all_tiff_frames(tmp_path):
    path = tmp_path / "multipage.tiff"
    images = [Image.new("RGB", (20, 30), color) for color in ("red", "green", "blue")]
    images[0].save(path, save_all=True, append_images=images[1:])
    pairs = list(oe._iter_pages_as_image_pairs(str(path), 150, 300))
    assert len(pairs) == 3
    assert [low.getpixel((0, 0)) for low, _high in pairs] == [(255, 0, 0), (0, 128, 0), (0, 0, 255)]


def test_image_iterator_closes_source_even_when_stopped_early(monkeypatch):
    source = Image.new("RGB", (20, 30), "white")
    closed = []
    real_close = source.close
    def close():
        closed.append(True)
        real_close()
    monkeypatch.setattr(source, "close", close)
    monkeypatch.setattr(Image, "open", lambda _path: source)
    iterator = oe._iter_pages_as_images("test.tiff")
    next(iterator)
    iterator.close()
    assert closed


@pytest.mark.parametrize("total", [1, 3])
def test_page_rendering_holds_the_global_cpu_permit(monkeypatch, total):
    sem = threading.BoundedSemaphore(1)
    monkeypatch.setattr(oe, "_OCR_CPU_BUDGET", 1 if total == 1 else 2)
    monkeypatch.setattr(oe, "_OCR_CPU_SEMAPHORE", sem)
    def images():
        for i in range(total):
            acquired = sem.acquire(blocking=False)
            if acquired:
                sem.release()
            assert not acquired, "page was rendered without holding its memory/CPU permit"
            yield i
    assert oe._ocr_pages_parallel(images(), lambda _i, img: img, total=total) == list(range(total))
    assert sem.acquire(blocking=False)
    sem.release()


def test_page_iterator_is_closed_after_worker_failure(monkeypatch):
    monkeypatch.setattr(oe, "_OCR_CPU_BUDGET", 1)
    monkeypatch.setattr(oe, "_OCR_CPU_SEMAPHORE", threading.BoundedSemaphore(1))
    closed = []
    def images():
        try:
            yield 1
            yield 2
        finally:
            closed.append(True)
    iterator = images()
    def worker(_i, _img):
        raise RuntimeError("OCR failed")
    with pytest.raises(RuntimeError, match="OCR failed"):
        oe._ocr_pages_parallel(iterator, worker, total=2)
    assert closed


@pytest.mark.parametrize("engine_cls", [oe.RapidOCREngine, oe.OSNativeEngine])
def test_tables_remain_in_page_reading_order(engine_cls, monkeypatch):
    image = Image.new("RGB", (100, 200), "white")
    engine = engine_cls(use_preprocessing=False, preprocessing_options={"detect_tables": True})
    monkeypatch.setattr(engine, "_prepare_image", lambda img: (img, [object()], [], []))
    monkeypatch.setattr(oe, "_load_manual_preprocess_regions", lambda *_: [])
    monkeypatch.setattr(oe, "_manual_table_paragraphs", lambda *_: [])
    monkeypatch.setattr(oe, "_detected_table_texts_and_bboxes", lambda *_: (["| TABLE |"], [(10, 140, 80, 30)]))
    lines = [{"text": "INTRODUCTION", "bbox": [10, 20, 80, 20], "words": []}]
    if engine_cls is oe.RapidOCREngine:
        monkeypatch.setattr(engine, "_ocr_single_image", lambda _: lines)
        page, text, structured = engine._process_page("test.pdf", 1, 1, image)
    else:
        monkeypatch.setattr(engine, "_ocr_image_batch", lambda _: [lines])
        monkeypatch.setattr(oe, "_iter_pages_as_images", lambda *_: iter([image]))
        monkeypatch.setattr(oe, "_count_input_pages", lambda *_: 1)
        text, structured, pages = engine._run_all_pages("test.pdf")
        page = pages[0]
    assert text.index("INTRODUCTION") < text.index("TABLE")
    assert page.paragraphs[0]["text"] == "INTRODUCTION"
    assert structured[0][0] == "INTRODUCTION"


def test_native_blank_page_preserves_its_dimensions(monkeypatch):
    image = Image.new("RGB", (120, 200), "white")
    engine = oe.OSNativeEngine(use_preprocessing=False, skip_blank_pages=True)
    monkeypatch.setattr(oe, "_iter_pages_as_images", lambda *_: iter([image]))
    monkeypatch.setattr(oe, "_count_input_pages", lambda *_: 1)
    monkeypatch.setattr(oe, "_load_manual_preprocess_regions", lambda *_: [])
    monkeypatch.setattr(oe, "_should_skip_blank_page", lambda *_: True)
    _text, _structured, pages = engine._run_all_pages("test.pdf")
    assert (pages[0].width_px, pages[0].height_px) == (120, 200)


def test_geometry_flag_tracks_real_crop_but_not_plain_upscale():
    arr = np.full((200, 160), 255, dtype=np.uint8)
    arr[:, :10] = 0
    cropped = preprocess_for_ocr(Image.fromarray(arr), auto_crop=True, deskew=False, auto_rotate=False, denoise=False, binarize=False)
    assert cropped.width < 160
    assert cropped.info["batchocr_geometry_transformed"] is True
    unchanged = preprocess_for_ocr(Image.new("RGB", (160, 200), "white"), auto_crop=True, upscale=2, deskew=False, auto_rotate=False, denoise=False, binarize=False)
    assert unchanged.size == (320, 400)
    assert unchanged.info["batchocr_geometry_transformed"] is False


def test_geometry_flag_survives_region_detection_and_manual_masks(monkeypatch):
    from common import preprocessing as pp
    monkeypatch.setattr(pp, "_detect_orientation_onnx", lambda *_: 180)
    image, *_ = pp.preprocess_and_detect_tables(
        Image.new("RGB", (160, 200), "white"), deskew=False, denoise=False, binarize=False, upscale=2,
    )
    masked = oe._apply_manual_non_text_regions(image, [{"type": "figure", "action": "remove", "x": 0, "y": 0, "w": 10, "h": 10}])
    assert masked.info["batchocr_geometry_transformed"] is True


@pytest.mark.parametrize("engine_cls", [oe.TesseractEngine, oe.RapidOCREngine, oe.OSNativeEngine])
def test_geometry_flag_reaches_serialized_blank_pages(engine_cls, monkeypatch):
    monkeypatch.setattr(oe, "find_tesseract", lambda: None)
    image = Image.new("RGB", (120, 200), "white")
    image.info["batchocr_geometry_transformed"] = True
    engine = engine_cls(use_preprocessing=False, skip_blank_pages=True)
    monkeypatch.setattr(oe, "_iter_pages_as_images", lambda *_: iter([image]))
    monkeypatch.setattr(oe, "_count_input_pages", lambda *_: 1)
    monkeypatch.setattr(oe, "_load_manual_preprocess_regions", lambda *_: [])
    monkeypatch.setattr(oe, "_should_skip_blank_page", lambda *_: True)
    if engine_cls is oe.RapidOCREngine:
        monkeypatch.setattr(engine, "_lazy_init", lambda: None)
    result = engine.process_pdf_paged("test.pdf")
    assert result.to_json(engine.name, "test.pdf", 300)["pages"][0]["geometry_transformed"] is True


def test_neural_diacritics_restoration_preserves_addresses(monkeypatch):
    from common import romanian_diacritics as rd
    monkeypatch.setattr(rd, "_try_neural_ro_diacritics", lambda text: text.replace("si", "și"))
    text = "text si test https://site.test/casi user@site.test"
    assert rd.restore_romanian_diacritics(text) == "text și test https://site.test/casi user@site.test"


def test_neural_diacritics_cannot_delete_words_or_change_layout(monkeypatch):
    import sys
    from types import SimpleNamespace
    from common import romanian_diacritics as rd

    monkeypatch.delenv("BATCHOCR_DIACRITICS_BUILTIN", raising=False)
    source = "si text\noriginal"
    monkeypatch.setitem(sys.modules, "ro_diacritics", SimpleNamespace(restore_diacritics=lambda _: "și text"))
    assert rd._try_neural_ro_diacritics(source) is None
    monkeypatch.setitem(sys.modules, "ro_diacritics", SimpleNamespace(restore_diacritics=lambda _: "și text\noriginal"))
    assert rd._try_neural_ro_diacritics(source) == "și text\noriginal"


@pytest.mark.parametrize("output", ["text", "structured"])
def test_tesseract_text_output_does_not_duplicate_manual_table(monkeypatch, output):
    import pytesseract
    monkeypatch.setattr(oe, "find_tesseract", lambda: None)
    engine = oe.TesseractEngine(use_preprocessing=False)
    image = Image.new("RGB", (100, 200), "white")
    monkeypatch.setattr(oe, "_load_manual_preprocess_regions", lambda *_: [{"type": "table", "x": 10, "y": 60, "w": 80, "h": 20}])
    monkeypatch.setattr(oe, "_ocr_manual_table_region", lambda *_: "| CELL |")
    monkeypatch.setattr(pytesseract, "image_to_string", lambda *_a, **_k: b"INTRO\nCELL")
    monkeypatch.setattr(pytesseract, "image_to_data", lambda *_a, **_k: {
        "text": ["INTRO", "CELL"], "left": [10, 10], "top": [20, 120], "width": [80, 80],
        "height": [20, 20], "block_num": [1, 2], "par_num": [1, 1], "line_num": [1, 1], "conf": [95, 95],
    })
    if output == "text":
        text = engine._ocr_text_page("test.pdf", 1, image)
    else:
        monkeypatch.setattr(oe, "_iter_pages_as_images", lambda *_: iter([image]))
        monkeypatch.setattr(oe, "_count_input_pages", lambda *_: 1)
        text = "\n".join(p[0] for p in engine.process_pdf_structured("test.pdf"))
    assert text.count("CELL") == 1
    assert text.index("INTRO") < text.index("CELL")


@pytest.mark.parametrize("engine_cls", [oe.TesseractEngine, oe.RapidOCREngine, oe.OSNativeEngine])
def test_failed_table_ocr_does_not_discard_recognized_body_text(engine_cls, monkeypatch):
    import pytesseract
    monkeypatch.setattr(oe, "find_tesseract", lambda: None)
    engine = engine_cls(use_preprocessing=False)
    image = Image.new("RGB", (100, 200), "white")
    monkeypatch.setattr(oe, "_load_manual_preprocess_regions", lambda *_: [{"type": "table", "x": 10, "y": 60, "w": 80, "h": 20}])
    monkeypatch.setattr(oe, "_ocr_manual_table_region", lambda *_: None)
    lines = [{"text": "PRESERVED CELL", "bbox": [10, 120, 80, 20], "words": []}]
    if engine_cls is oe.TesseractEngine:
        monkeypatch.setattr(pytesseract, "image_to_data", lambda *_a, **_k: {
            "text": ["PRESERVED CELL"], "left": [10], "top": [120], "width": [80],
            "height": [20], "block_num": [1], "par_num": [1], "line_num": [1], "conf": [95],
        })
        _page, text = engine._ocr_paged_page("test.pdf", 1, 1, image)
    elif engine_cls is oe.RapidOCREngine:
        monkeypatch.setattr(engine, "_ocr_single_image", lambda _: lines)
        _page, text, _structured = engine._process_page("test.pdf", 1, 1, image)
    else:
        monkeypatch.setattr(engine, "_ocr_image_batch", lambda _: [lines])
        monkeypatch.setattr(oe, "_iter_pages_as_images", lambda *_: iter([image]))
        monkeypatch.setattr(oe, "_count_input_pages", lambda *_: 1)
        text, _structured, _pages = engine._run_all_pages("test.pdf")
    assert "PRESERVED CELL" in text


@pytest.mark.parametrize("backend", ["winrt-python", "winrt-powershell"])
def test_native_resizes_to_runtime_limit_and_maps_boxes_back(backend, monkeypatch):
    engine = oe.OSNativeEngine(use_preprocessing=False)
    monkeypatch.setattr(oe, "_detect_os_native_backend", lambda: backend)
    monkeypatch.setattr(engine, "_get_winrt_max_image_dimension", lambda _: 100, raising=False)
    def recognize(images):
        assert images[0].size == (50, 100)
        return [[{"text": "word", "bbox": [5, 10, 25, 10], "words": [{"text": "word", "bbox": [5, 10, 25, 10]}]}]]
    method = "_ocr_images_winrt_python" if backend == "winrt-python" else "_ocr_images_winrt_powershell"
    monkeypatch.setattr(engine, method, recognize)
    lines = engine._ocr_image_batch([Image.new("RGB", (200, 400), "white")])[0]
    assert lines[0]["bbox"] == [20, 40, 100, 40]
    assert lines[0]["words"][0]["bbox"] == [20, 40, 100, 40]


def test_native_reports_missing_page_results_instead_of_empty_success(monkeypatch):
    engine = oe.OSNativeEngine(use_preprocessing=False)
    monkeypatch.setattr(oe, "_detect_os_native_backend", lambda: "winrt-powershell")
    monkeypatch.setattr(engine, "_get_winrt_max_image_dimension", lambda _: 100, raising=False)
    monkeypatch.setattr(engine, "_ocr_images_winrt_powershell", lambda _: [])
    with pytest.raises(RuntimeError, match="pagini"):
        engine._ocr_image_batch([Image.new("RGB", (50, 50), "white")])
