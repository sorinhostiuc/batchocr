"""Contract tests for BatchOCR v4 fast engines (OS Native, Tesseract, RapidOCR, Docling)."""
from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

import common.ocr_engines as oe
from common.api import Api


def test_v4_exposes_exactly_four_fast_engines():
    assert oe.ENGINE_ORDER == ("os_native", "tesseract", "rapidocr", "docling")
    assert set(oe.ENGINE_LABELS.keys()) == {"os_native", "tesseract", "rapidocr", "docling"}
    fast = oe.list_engines_fast()
    assert list(fast.keys()) == ["os_native", "tesseract", "rapidocr", "docling"]


def test_v4_canonical_aliases_and_removed_v3_rejection():
    assert oe.canonical_engine_id("apple-vision") == "os_native"
    assert oe.canonical_engine_id("winrt") == "os_native"
    assert oe.canonical_engine_id("pp-ocrv5") == "rapidocr"
    assert oe.require_engine_allowed("rapidocr") == "rapidocr"
    assert oe.require_engine_allowed("os_native") == "os_native"

    for removed in ("surya", "chandra", "chandra2", "dots_mocr", "paddleocr_vl"):
        with pytest.raises(ValueError, match="BatchOCR v4"):
            oe.require_engine_allowed(removed)


def test_normalize_settings_for_v4_migrates_legacy_v3_engines():
    settings = {
        "engine": "chandra2",
        "autoHandwriting": True,
        "chandra": {"maxTokens": 4096},
        "vlm": {"common": {"serverUrl": "http://localhost:8000"}},
        "formats": ["txt"],
    }
    normalized, notices = oe.normalize_settings_for_v4(settings)

    assert normalized["engine"] == "tesseract"
    assert normalized["autoHandwriting"] is False
    assert "chandra" not in normalized
    assert "vlm" not in normalized
    assert any("Tesseract" in msg for msg in notices)


def test_get_engine_instantiates_all_four_engines():
    for name in oe.ENGINE_ORDER:
        eng = oe.get_engine(name, languages="ron+eng", preprocessing_options={"detect_tables": True})
        assert eng.name == name


def test_rapidocr_lang_rec_maps_romanian_to_latin_and_cyrillic_properly():
    assert oe._resolve_rapidocr_lang_rec(["ron", "eng"]) == "latin"
    assert oe._resolve_rapidocr_lang_rec(["fra", "deu"]) == "latin"
    assert oe._resolve_rapidocr_lang_rec(["rus", "ukr"]) == "cyrillic"
    assert oe._resolve_rapidocr_lang_rec(["ell"]) == "el"


def test_assemble_lines_to_page_orders_two_columns_and_excludes_hf():
    lines = [
        {"text": "Antet repetitiv", "bbox": [50, 10, 400, 20], "words": []},
        {"text": "stanga 1", "bbox": [80, 140, 340, 24], "words": []},
        {"text": "dreapta 1", "bbox": [560, 142, 340, 24], "words": []},
        {"text": "stanga 2", "bbox": [80, 172, 340, 24], "words": []},
        {"text": "dreapta 2", "bbox": [560, 174, 340, 24], "words": []},
        {"text": "stanga 3", "bbox": [80, 204, 340, 24], "words": []},
        {"text": "dreapta 3", "bbox": [560, 206, 340, 24], "words": []},
        {"text": "Pagina 1", "bbox": [450, 1175, 100, 20], "words": []},
    ]

    text, structured, paragraphs, _words = oe._assemble_lines_to_page(
        lines,
        width=1000,
        height=1200,
        page_idx=1,
        exclude_header_footer=True,
        header_ratio=0.05,
        footer_ratio=0.05,
    )

    assert "Antet repetitiv" not in text
    assert "Pagina 1" not in text
    assert text.index("stanga 1") < text.index("stanga 3") < text.index("dreapta 1")
    assert len(structured) == len(paragraphs) >= 2


def test_docling_fast_backend_resolution(monkeypatch):
    monkeypatch.setattr(oe, "_detect_rapidocr_backend", lambda: ("rapidocr", "onnxruntime"))
    monkeypatch.setattr(oe.sys, "platform", "win32")
    monkeypatch.setattr(oe, "find_tesseract", lambda: "C:/tesseract.exe")
    assert oe.resolve_docling_ocr_backend("auto") == "rapidocr"
    assert oe.resolve_docling_ocr_backend("auto", languages=["eng"]) == "rapidocr"
    # Pentru română (`ron`), Docling auto preferă Tesseract (PP-OCRv5 Latin omite ă/ș/ț)
    assert oe.resolve_docling_ocr_backend("auto", languages=["ron", "eng"]) == "tesseract"
    assert oe.resolve_docling_ocr_backend("tesseract") == "tesseract"

    # Torch PP-OCRv4 fallback must NOT be auto-selected by Docling (slow + missing ă/ș/ț)
    monkeypatch.setattr(oe, "_detect_rapidocr_backend", lambda: ("rapidocr", "torch"))
    assert oe.resolve_docling_ocr_backend("auto") == "tesseract"
    assert oe.resolve_docling_ocr_backend("rapidocr") == "rapidocr"

    monkeypatch.setattr(oe, "_detect_rapidocr_backend", lambda: (None, None))
    assert oe.resolve_docling_ocr_backend("auto") == "tesseract"


def test_preview_url_uses_local_path_not_file_uri():
    import common.main as app_main

    url = app_main.get_preview_url()
    assert not url.startswith("file://")
    assert url.endswith("preview.html")


def test_batch_processor_forwards_all_advanced_preprocessing_options(tmp_path):
    from common.batch_processor import BatchProcessor

    bp = BatchProcessor(
        source_dirs=[str(tmp_path)],
        dest_dir=str(tmp_path),
        preprocessing_options={
            "enabled": True,
            "denoiseMethod": "bilateral",
            "clahe": True,
            "claheClipLimit": 3.5,
            "sharpen": True,
            "sharpenStrength": 1.8,
            "illumNorm": True,
            "morphOpen": True,
            "morphOpenKernel": 3,
            "morphRepair": True,
            "morphRepairKernel": 2,
            "upscale": 2.0,
            "stampDetect": True,
            "removeStamps": True,
        },
    )
    opts = bp.preprocessing_options
    assert opts["denoise_method"] == "bilateral"
    assert opts["clahe"] is True
    assert opts["clahe_clip_limit"] == 3.5
    assert opts["sharpen"] is True
    assert opts["sharpen_strength"] == 1.8
    assert opts["illum_norm"] is True
    assert opts["morph_open"] is True
    assert opts["morph_open_kernel"] == 3
    assert opts["morph_repair"] is True
    assert opts["morph_repair_kernel"] == 2
    assert opts["upscale"] == 2.0
    assert opts["detect_stamps"] is True
    assert opts["remove_stamps"] is True

    bp_off = BatchProcessor(
        source_dirs=[str(tmp_path)],
        dest_dir=str(tmp_path),
        preprocessing_options={"enabled": False, "clahe": True, "sharpen": True, "removeStamps": True, "upscale": 2.0},
    )
    assert bp_off.preprocessing_options["clahe"] is False
    assert bp_off.preprocessing_options["sharpen"] is False
    # Zone operations are independent of the image-filter master switch.
    assert bp_off.preprocessing_options["remove_stamps"] is True
    assert bp_off.preprocessing_options["upscale"] == 1.0


def test_frontend_enforce_one_format_includes_all_six_formats():
    js = (Path(__file__).resolve().parents[1] / "frontend" / "src" / "main.js").read_text(encoding="utf-8")
    assert "['#fmt-txt', '#fmt-docx', '#fmt-html', '#fmt-md', '#fmt-json', '#fmt-pdf']" in js
    assert "!txt?.checked && !docx?.checked && !html?.checked && !md?.checked && !json?.checked && !pdf?.checked" in js
    assert "jumpToLowConfidenceItem" in js
    assert "openEngineCompareModal" in js


def test_api_product_info_reports_v4_metadata():
    info = Api().get_product_info()
    assert info["id"] == "v4"
    assert info["version"] == "4.0.0"
    assert info["allowedEngines"] == ["os_native", "tesseract", "rapidocr", "docling"]
    assert info["osNativeLabel"] in {"Apple Vision", "Windows OCR", "OS Native"}


def test_upgrade1_markdown_structured_json_and_pdf_bookmarks(tmp_path):
    import json
    import fitz
    from common import md_json_writer, searchable_pdf

    paged = oe.PagedOCRResult(
        text="CAPITOLUL I\n\nArticolul 1\n\nText de test cu diacritice: ăâîșț.",
        pages=[
            oe.PageOCR(
                page=1,
                original_page=1,
                rotation_applied=0,
                width_px=800,
                height_px=1000,
                paragraphs=[
                    {"id": "p1_0", "bbox": [50, 50, 400, 36], "text": "CAPITOLUL I", "kind": "heading", "conf": 0.96},
                    {"id": "p1_1", "bbox": [50, 120, 400, 28], "text": "Articolul 1", "kind": "article_start", "conf": 0.91},
                    {"id": "p1_2", "bbox": [50, 180, 680, 40], "text": "Text de test cu diacritice: ăâîșț.", "kind": "paragraph", "conf": 0.62, "low_conf_words": ["diacritice:"]},
                ],
                words=[
                    {"text": "CAPITOLUL", "bbox": [50, 50, 160, 36], "conf": 0.96},
                    {"text": "I", "bbox": [220, 50, 20, 36], "conf": 0.96},
                ],
            )
        ],
    )

    md_path = tmp_path / "doc.md"
    md_json_writer.write_markdown(paged.text, md_path, title="Test Doc", paged=paged)
    md_content = md_path.read_text(encoding="utf-8")
    assert "## CAPITOLUL I" in md_content
    assert "## Articolul 1" in md_content
    assert "ăâîșț" in md_content

    json_path = md_json_writer.json_output_path_for(tmp_path / "doc")
    assert json_path.name == "doc.structured.json"
    md_json_writer.write_structured_json(
        paged.text,
        json_path,
        source_path=str(tmp_path / "doc.pdf"),
        engine="tesseract",
        languages="ron+eng",
        paged=paged,
    )
    payload = json.loads(json_path.read_text(encoding="utf-8"))
    assert payload["schema"] == "batchocr.v4.document"
    assert payload["engine"] == "tesseract"
    assert len(payload["pages"]) == 1
    assert payload["pages"][0]["paragraphs"][2]["confidence"] == 0.62
    assert len(payload["headings"]) >= 2

    # Creează un PDF minimal și verifică inserarea automată de marcaje (TOC)
    src_pdf = tmp_path / "src.pdf"
    doc = fitz.open()
    doc.new_page(width=595, height=842)
    doc.save(str(src_pdf))
    doc.close()

    out_pdf = tmp_path / "out_searchable.pdf"
    stats = searchable_pdf.write_searchable_pdf(str(src_pdf), out_pdf, paged, dpi=150)
    assert stats["bookmarks"] >= 2
    with fitz.open(str(out_pdf)) as out_doc:
        toc = out_doc.get_toc()
        assert len(toc) >= 2
        assert any("CAPITOLUL I" in entry[1] for entry in toc)


def test_upgrade2_compare_engines_on_page(tmp_path):
    from PIL import Image, ImageDraw

    img_path = tmp_path / "sample.png"
    img = Image.new("RGB", (900, 260), "white")
    draw = ImageDraw.Draw(img)
    draw.text((40, 80), "CONTRACT DE PRESTARI SERVICII 2026", fill="black")
    img.save(img_path)

    res = Api().compare_engines_on_page(
        str(img_path),
        page=1,
        engines=["os_native", "tesseract"],
        ocr_languages="ron+eng",
        include_docling=False,
    )
    assert res["ok"] is True
    assert res["page"] == 1
    assert len(res["results"]) == 2
    assert any(r["ok"] and r["chars"] > 0 for r in res["results"])
    for r in res["results"]:
        assert "elapsed_ms" in r
        assert "diacritics" in r


def test_upgrade3_assemble_lines_propagates_confidence():
    lines = [
        {"text": "Linie clara", "bbox": [50, 100, 300, 24], "words": [], "conf": 0.94},
        {"text": "Linie neclara", "bbox": [50, 260, 300, 24], "words": [], "conf": 0.58},
    ]
    _txt, _struct, paragraphs, _words = oe._assemble_lines_to_page(
        lines, width=1000, height=1200, page_idx=1,
    )
    confs = [p.get("conf") for p in paragraphs]
    assert 0.94 in confs
    assert 0.58 in confs


def test_upgrade4_auto_crop_and_punch_holes_and_forwarding(tmp_path):
    import numpy as np
    from PIL import Image
    from common.batch_processor import BatchProcessor
    from common.preprocessing import auto_crop_black_borders, remove_punch_holes_from_gray, preprocess_for_ocr

    # Imagine 400x300 albă cu bandă neagră de 20px pe toate laturile + 2 găuri de perforator pe stânga
    gray = np.full((400, 300), 248, dtype=np.uint8)
    gray[:20, :] = 10
    gray[-20:, :] = 10
    gray[:, :20] = 10
    gray[:, -20:] = 10
    cropped = auto_crop_black_borders(gray)
    assert cropped.shape[0] < 380 and cropped.shape[1] < 280
    assert float(cropped.mean()) > 230.0

    # Testează eliminarea perforațiilor circulare din marginea stângă
    import cv2
    page = np.full((600, 450), 245, dtype=np.uint8)
    cv2.circle(page, (22, 180), 9, 15, thickness=-1)
    cv2.circle(page, (22, 420), 9, 15, thickness=-1)
    cleaned = remove_punch_holes_from_gray(page, cv2)
    assert int(cleaned[180, 22]) > 200
    assert int(cleaned[420, 22]) > 200

    # Pipeline integrat preprocess_for_ocr
    pil_in = Image.fromarray(gray)
    pil_out = preprocess_for_ocr(
        pil_in, deskew=False, binarize=False, denoise=False, auto_rotate=False,
        auto_crop=True, remove_punch_holes=True,
    )
    assert pil_out.width < 300 and pil_out.height < 400

    # BatchProcessor forwarding
    bp = BatchProcessor(
        source_dirs=[str(tmp_path)],
        dest_dir=str(tmp_path),
        preprocessing_options={"enabled": True, "autoCrop": True, "removePunchHoles": True},
    )
    assert bp.preprocessing_options["auto_crop"] is True
    assert bp.preprocessing_options["remove_punch_holes"] is True


def test_upgrade5_onnx_provider_and_romanian_diacritics(monkeypatch):
    from common.romanian_diacritics import normalize_cedillas, restore_romanian_diacritics

    # 5a: ONNX execution provider detection
    ep = oe._detect_onnx_execution_provider()
    assert "provider" in ep and "accelerator" in ep
    monkeypatch.setenv("BATCHOCR_ONNX_CPU", "1")
    ep_cpu = oe._detect_onnx_execution_provider()
    assert ep_cpu["accelerator"] in {"cpu", "none"}

    # 5b: Romanian diacritic restoration (zero-dep offline)
    assert normalize_cedillas("Şi ţara noastră") == "Și țara noastră"

    sample = "Buna ziua! Romania, Bucuresti si stiinta in 2026."
    restored = restore_romanian_diacritics(sample)
    assert restored == "Bună ziua! România, București și știință în 2026."

    formal = "Va rugam sa transmiteti hotararea fara intarziere catre instanta."
    restored_formal = restore_romanian_diacritics(formal)
    assert "Vă rugăm să" in restored_formal
    assert "hotărârea" in restored_formal
    assert "fără întârziere către instanță" in restored_formal

    # Protecție email, URL, acronime și posesiv „sa”
    protected = "Contact: ion@example.com, https://anaf.ro/in/test, SRL, CNP. Casa sa este mare, iar el vrea sa plece."
    restored_prot = restore_romanian_diacritics(protected)
    assert "ion@example.com" in restored_prot
    assert "https://anaf.ro/in/test" in restored_prot
    assert "SRL, CNP" in restored_prot
    assert "Casa sa este mare" in restored_prot
    assert "vrea să plece" in restored_prot

    # Text pur englezesc rămâne neatins
    eng = "This is a plain English sentence in 2026 with no Romanian."
    assert restore_romanian_diacritics(eng) == eng
