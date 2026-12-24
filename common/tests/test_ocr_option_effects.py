import json
from pathlib import Path
from types import SimpleNamespace

import fitz
import numpy as np
import pytest
from PIL import Image, ImageDraw, ImageFont

from common import ocr_engines as oe
from common import preprocessing as pp
from common.batch_processor import BatchProcessor

ENGINES = ("tesseract", "os_native", "rapidocr", "docling")
BASE = dict(enabled=True, autoRotate=False, autoCrop=False, deskew=False,
            denoise=False, binarize=False, clahe=False, sharpen=False,
            illumNorm=False, morphOpen=False, morphRepair=False, upscale=1, dpi=150)


def make_engine(name, **options):
    settings = BatchProcessor._normalize_preprocessing_options({**BASE, **options})
    return oe.get_engine(name, languages="eng", use_preprocessing=settings["enabled"],
                         preprocessing_options=settings, dpi=settings["dpi"],
                         skip_blank_pages=settings["skip_blank_pages"])


def noise_image():
    rng = np.random.default_rng(159)
    gradient = np.tile(np.linspace(140, 240, 240), (180, 1))
    values = np.clip(gradient + rng.normal(0, 8, gradient.shape), 0, 255).astype("uint8")
    values[45:65, 35:170] = 50
    return Image.fromarray(values)


@pytest.mark.parametrize("engine_name", ENGINES)
@pytest.mark.parametrize("method", ["adaptive", "otsu", "global"])
def test_selected_binarization_really_changes_pixels_for_every_engine(engine_name, method):
    image = noise_image()
    prepared = make_engine(engine_name, binarize=True, binarizeMethod=method)._prepare_image(image)[0]
    assert set(np.unique(prepared)) <= {0, 255}
    assert not np.array_equal(np.asarray(image), np.asarray(prepared))


@pytest.mark.parametrize("engine_name", ENGINES)
def test_disabled_filters_leave_pixels_and_size_unchanged(engine_name):
    image = noise_image().convert("RGB")
    prepared = make_engine(engine_name, enabled=False, denoise=True, binarize=True, upscale=2)._prepare_image(image)[0]
    assert prepared.size == image.size
    np.testing.assert_array_equal(prepared, image)


@pytest.mark.parametrize("options", [
    {"denoise": True, "denoiseMethod": "median"},
    {"denoise": True, "denoiseMethod": "bilateral"},
    {"denoise": True, "denoiseMethod": "nlm", "denoiseLevel": 20},
    {"clahe": True}, {"sharpen": True}, {"illumNorm": True},
    {"morphOpen": True}, {"morphRepair": True},
])
def test_filter_toggle_has_actual_pixel_effect(options):
    image = noise_image()
    prepared = make_engine("tesseract", **options)._prepare_image(image)[0]
    assert prepared.size == image.size
    assert np.count_nonzero(np.asarray(prepared) != np.asarray(image)) > 100


@pytest.mark.parametrize("engine_name", ENGINES)
def test_stamp_removal_runs_without_detection_checkbox_or_filter_master(engine_name):
    image = Image.new("RGB", (500, 500), "white")
    draw = ImageDraw.Draw(image)
    draw.ellipse((180, 180, 320, 320), outline="red", width=15)
    draw.rectangle((210, 245, 290, 255), fill="black")
    plain = make_engine(engine_name, enabled=False)._prepare_image(image)[0]
    cleaned, _tables, _figures, stamps = make_engine(engine_name, enabled=False, removeStamps=True)._prepare_image(image)
    assert stamps
    assert plain.getpixel((250, 185)) == (255, 0, 0)
    assert cleaned.convert("RGB").getpixel((250, 185)) == (255, 255, 255)
    assert cleaned.convert("RGB").getpixel((250, 250)) == (0, 0, 0)


@pytest.mark.parametrize("engine_name", ENGINES)
def test_table_detection_is_independent_from_image_filter_master(engine_name):
    image = Image.new("RGB", (500, 500), "white")
    draw = ImageDraw.Draw(image)
    for pos in (100, 200, 300, 400):
        draw.line((100, pos, 400, pos), fill="black", width=3)
        draw.line((pos, 100, pos, 400), fill="black", width=3)
    assert not make_engine(engine_name, enabled=False)._prepare_image(image)[1]
    prepared, tables, _figures, _stamps = make_engine(engine_name, enabled=False, tableDetect=True)._prepare_image(image)
    assert tables
    np.testing.assert_array_equal(prepared, image)


def font(size=40):
    for path in (r"C:\Windows\Fonts\arial.ttf", "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"):
        if Path(path).is_file():
            return ImageFont.truetype(path, size)
    pytest.skip("A TrueType fixture font is needed")


def text_page():
    image = Image.new("RGB", (1000, 700), "white")
    draw = ImageDraw.Draw(image)
    draw.text((80, 35), "HEADER TOKEN", font=font(), fill="black")
    draw.text((80, 300), "BODY TOKEN", font=font(), fill="black")
    draw.text((80, 560), "FIGURE TOKEN", font=font(), fill="black")
    return image


@pytest.mark.skipif(not oe.find_tesseract(), reason="Real Tesseract runtime required")
def test_manual_figure_skip_changes_actual_ocr(tmp_path):
    source = tmp_path / "figure.png"
    text_page().save(source)
    baseline = make_engine("tesseract", enabled=False).process_pdf_paged(str(source)).text
    assert "FIGURE TOKEN" in baseline
    source.with_suffix(".png.prepregions.json").write_text(json.dumps({"regions": {"1": [
        {"type": "figure", "action": "skip", "source": "manual", "x": 0, "y": 70, "w": 100, "h": 30}
    ]}}), encoding="utf8")
    masked = make_engine("tesseract", enabled=False).process_pdf_paged(str(source)).text
    assert "BODY TOKEN" in masked
    assert "FIGURE" not in masked


@pytest.mark.skipif(not oe.find_tesseract(), reason="Real Tesseract runtime required")
def test_first_page_header_rule_uses_source_page_after_selection(tmp_path):
    source = tmp_path / "selected.png"
    text_page().save(source)
    engine = make_engine("tesseract", enabled=False)
    engine.exclude_header_footer = True
    engine.header_ratio = 0.2
    engine.footer_ratio = 0
    engine.header_first_only = True
    first = engine.process_pdf_paged(str(source), page_map=[1]).text
    later = engine.process_pdf_paged(str(source), page_map=[3]).text
    assert "HEADER" not in first
    assert "HEADER TOKEN" in later
    assert "BODY TOKEN" in first and "BODY TOKEN" in later


def test_docling_label_exclusion_respects_first_only_and_zero_percentage():
    from docling_core.types.doc import DocItemLabel
    engine = make_engine("docling", enabled=False)
    engine.header_ratio = 0.2
    engine.header_first_only = True
    item = SimpleNamespace(label=DocItemLabel.PAGE_HEADER, prov=[SimpleNamespace(page_no=1)])
    assert engine._item_excluded_by_hf(item, SimpleNamespace(), [1])
    assert not engine._item_excluded_by_hf(item, SimpleNamespace(), [3])
    engine.header_ratio = 0
    assert not engine._item_excluded_by_hf(item, SimpleNamespace(), [1])


def test_scanner_options_survive_filter_master_disabled():
    settings = BatchProcessor._normalize_preprocessing_options(dict(
        enabled=False, skipBlankPages=True, splitOnBlankPages=True,
        splitRanges="1-2;3-4", duplexRotate="even180", dpi=450,
    ))
    assert settings["skip_blank_pages"] and settings["split_on_blank_pages"]
    assert settings["split_ranges"] == "1-2;3-4"
    assert settings["duplex_rotate"] == "even180"
    assert settings["dpi"] == 450


@pytest.mark.parametrize("suffix", [".pdf", ".tiff"])
def test_selection_and_rotation_change_actual_working_document(tmp_path, suffix):
    from common.batch_processor import _build_working_pdf, _merge_rotations, _duplex_rotations, _pdf_page_count
    pages = []
    for color in ("red", "blue"):
        image = Image.new("RGB", (300, 200), "white")
        ImageDraw.Draw(image).rectangle((0, 0, 60, 30), fill=color)
        pages.append(image)
    source = tmp_path / ("source" + suffix)
    if suffix == ".tiff":
        pages[0].save(source, save_all=True, append_images=pages[1:])
    else:
        import io
        with fitz.open() as document:
            for image in pages:
                buffer = io.BytesIO()
                image.save(buffer, format="PNG")
                page = document.new_page(width=144, height=96)
                page.insert_image(page.rect, stream=buffer.getvalue())
            document.save(source)
    assert _pdf_page_count(source) == 2
    rotations = _merge_rotations({2: 90}, _duplex_rotations(2, "even180"))
    working = _build_working_pdf(str(source), [2], rotations, dpi=150)
    try:
        rendered = list(oe._iter_pages_as_images(working, 150))
        expected = pages[1].transpose(Image.Transpose.ROTATE_90)
        assert len(rendered) == 1 and rendered[0].size == expected.size
        np.testing.assert_array_equal(rendered[0], expected)
    finally:
        Path(working).unlink()


def test_tiff_split_options_have_actual_page_effect_with_filters_off(tmp_path):
    from common.batch_processor import _blank_page_split_ranges
    image = text_page()
    blank = Image.new("RGB", image.size, "white")
    source = tmp_path / "source.tiff"
    image.save(source, save_all=True, append_images=[blank, image, image])
    assert _blank_page_split_ranges(source) == [[1], [3, 4]]
    processor = BatchProcessor([], None, preprocessing_options={"enabled": False, "splitOnBlankPages": True})
    assert processor._split_segments(source, 4, [1, 4]) == [[1], [4]]
    processor = BatchProcessor([], None, preprocessing_options={"enabled": False, "splitRanges": "1-2;3-4"})
    assert processor._split_segments(source, 4, [1, 4]) == [[1], [4]]


@pytest.mark.parametrize("value", ["1-2;typo", "1-99", "0", "1;7"])
def test_invalid_split_range_never_silently_discards_requested_pages(value):
    from common.batch_processor import _parse_split_ranges
    with pytest.raises(ValueError):
        _parse_split_ranges(value, 4)


@pytest.mark.skipif(not oe.find_tesseract(), reason="Real Tesseract runtime required")
@pytest.mark.parametrize("skip_blank", [False, True])
def test_blank_input_preserves_requested_formats_unless_explicitly_skipped(tmp_path, skip_blank):
    from common.batch_processor import PDFFile, Status
    source = tmp_path / "blank.pdf"
    with fitz.open() as document:
        document.new_page(width=300, height=200)
        document.save(source)
    base = tmp_path / "out" / "blank"
    processor = BatchProcessor([], str(base.parent), spell_correction=False,
        output_formats=["txt", "docx", "pdf", "html", "md", "json"],
        preprocessing_options={"enabled": False, "skipBlankPages": skip_blank})
    result = processor._process_one(0, make_engine("tesseract", enabled=False, skipBlankPages=skip_blank), None,
                                    PDFFile(source, source.name, base))
    if skip_blank:
        assert result.status == Status.EMPTY
        assert not base.with_suffix(".docx").exists()
    else:
        assert result.status == Status.COMPLETED, result.error
        for suffix in (".txt", ".docx", ".html", ".md", ".structured.json"):
            assert base.with_name(base.name + suffix).is_file(), suffix
        pdfs = list(base.parent.glob("*.pdf"))
        assert len(pdfs) == 1
        with fitz.open(pdfs[0]) as document:
            assert document.page_count == 1
            assert document[0].get_text().strip() == ""


def test_docling_all_blank_skips_model_conversion_entirely(tmp_path):
    source = tmp_path / "blank.pdf"
    with fitz.open() as document:
        document.new_page(width=300, height=200)
        document.save(source)
    engine = make_engine("docling", enabled=False, skipBlankPages=True)
    result = engine.process_pdf_paged(str(source), page_map=[4])
    assert engine._converter is None
    assert result.text == "" and len(result.pages) == 1
    assert result.pages[0].original_page == 4
    assert result.pages[0].skipped_blank and result.pages[0].geometry_mapped


def test_docling_mixed_blank_preparation_omits_only_blank_converter_pages(tmp_path):
    source = tmp_path / "source.tiff"
    image = text_page()
    Image.new("RGB", image.size, "white").save(source, save_all=True, append_images=[image])
    geometry = {}
    with oe._manual_preprocessed_pdf(str(source), 150, skip_blank_pages=True, page_geometry=geometry) as prepared:
        with fitz.open(prepared) as document:
            assert document.page_count == 1
        assert geometry[1]["blank"] and "conversion_page" not in geometry[1]
        assert not geometry[2]["blank"] and geometry[2]["conversion_page"] == 1


def test_rapidocr_english_does_not_override_selected_greek_model():
    params, _backend = oe._rapidocr_params_for_v4(["ell", "eng"])
    assert oe._resolve_rapidocr_lang_rec(["ell", "eng"]) == "el"
    assert str(getattr(params["Rec.lang_type"], "value", params["Rec.lang_type"])) == "el"


@pytest.mark.parametrize("languages", [["ron", "rus"], ["ell", "rus"], ["chi_sim"], ["jpn", "eng"]])
def test_unsupported_rapidocr_language_combinations_are_explicit(languages):
    with pytest.raises(ValueError, match="Tesseract"):
        oe._resolve_rapidocr_lang_rec(languages)


@pytest.mark.skipif(__import__("sys").platform == "darwin", reason="Apple Vision is macOS only")
def test_explicit_docling_apple_vision_never_silently_selects_another_backend():
    with pytest.raises(ValueError, match="macOS"):
        oe.resolve_docling_ocr_backend("os_native", languages=["eng"])


@pytest.mark.parametrize("base,parameter,low,high", [
    ({"denoise": True, "denoiseMethod": "median"}, "denoiseLevel", 3, 25),
    ({"denoise": True, "denoiseMethod": "bilateral"}, "denoiseLevel", 3, 25),
    ({"denoise": True, "denoiseMethod": "nlm"}, "denoiseLevel", 3, 25),
    ({"clahe": True}, "claheClipLimit", 1, 4),
    ({"sharpen": True}, "sharpenStrength", 0.2, 2),
    ({"binarize": True}, "adaptiveBlockSize", 15, 99),
    ({"binarize": True}, "adaptiveC", 0, 15),
    ({"morphOpen": True}, "morphOpenKernel", 2, 5),
    ({"morphRepair": True}, "morphRepairKernel", 2, 3),
])
def test_numeric_filter_controls_change_actual_pixels(base, parameter, low, high):
    image = noise_image()
    first = make_engine("tesseract", **base, **{parameter: low})._prepare_image(image)[0]
    second = make_engine("tesseract", **base, **{parameter: high})._prepare_image(image)[0]
    assert np.count_nonzero(np.asarray(first) != np.asarray(second)) > 20


def test_punch_hole_and_crop_controls_change_source_pixels_and_dimensions():
    image = Image.new("RGB", (400, 500), "white")
    ImageDraw.Draw(image).ellipse((6, 240, 26, 260), fill="black")
    untouched = make_engine("tesseract")._prepare_image(image)[0]
    cleaned = make_engine("tesseract", removePunchHoles=True)._prepare_image(image)[0]
    assert untouched.getpixel((16, 250)) == 0
    assert cleaned.getpixel((16, 250)) == 255
    from PIL import ImageOps
    bordered = ImageOps.expand(image, border=20, fill="black")
    cropped = make_engine("tesseract", autoCrop=True)._prepare_image(bordered)[0]
    assert cropped.width < bordered.width and cropped.height < bordered.height


@pytest.mark.skipif(not oe.find_tesseract(), reason="Real Tesseract runtime required")
def test_actual_tiff_batch_honors_selected_frame_user_rotation_and_duplex(tmp_path):
    from common.batch_processor import PDFFile, Status
    first = text_page()
    ImageDraw.Draw(first).text((80, 420), "DISCARD FIRST", font=font(), fill="black")
    second = text_page()
    ImageDraw.Draw(second).text((80, 420), "KEEP SECOND", font=font(), fill="black")
    second = second.transpose(Image.Transpose.ROTATE_90)
    source = tmp_path / "source.tiff"
    first.save(source, save_all=True, append_images=[second])
    base = tmp_path / "out" / "source"
    processor = BatchProcessor([], str(base.parent), spell_correction=False,
        output_formats=["txt", "json"], preview_state={str(source): {"included_pages": [2], "rotations": {2: 270}}},
        preprocessing_options={"enabled": False, "duplexRotate": "even180", "dpi": 150})
    result = processor._process_one(0, make_engine("tesseract", enabled=False), None,
                                    PDFFile(source, source.name, base))
    assert result.status == Status.COMPLETED, result.error
    text = base.with_suffix(".txt").read_text(encoding="utf8")
    assert "KEEP SECOND" in text and "DISCARD" not in text
    from common.sidecar import read_sidecar
    sidecar = read_sidecar(base)
    assert len(sidecar["pages"]) == 1
    assert sidecar["pages"][0]["original_page"] == 2
    assert sidecar["pages"][0]["rotation_applied"] == 90


@pytest.mark.parametrize("ink", [0, 240])
def test_sparse_or_faint_words_are_never_treated_as_blank_separator(ink):
    image = Image.new("L", (2000, 2000), 255)
    ImageDraw.Draw(image).text((500, 500), "KEEP", font=font(40), fill=ink)
    assert np.count_nonzero(np.asarray(image) < 245) / 4_000_000 < 0.0015
    assert not pp.is_blank_page(image)
    assert not oe._should_skip_blank_page(image, True)


@pytest.mark.parametrize("engine_name", ENGINES)
def test_figure_detector_toggle_returns_regions_without_altering_disabled_filters(engine_name):
    values = np.full((500, 500), 255, dtype="uint8")
    values[150:350, 150:350] = np.random.default_rng(25).integers(50, 200, (200, 200), dtype="uint8")
    image = Image.fromarray(values).convert("RGB")
    assert not make_engine(engine_name, enabled=False)._prepare_image(image)[2]
    processed, _tables, figures, _stamps = make_engine(engine_name, enabled=False, figureDetect=True)._prepare_image(image)
    assert figures
    np.testing.assert_array_equal(processed, image)


@pytest.mark.parametrize("engine_name", ENGINES)
def test_stamp_detection_without_removal_preserves_original_color(engine_name):
    image = Image.new("RGB", (500, 500), "white")
    ImageDraw.Draw(image).ellipse((180, 180, 320, 320), outline="red", width=15)
    processed, _tables, _figures, stamps = make_engine(engine_name, enabled=False, stampDetect=True)._prepare_image(image)
    assert stamps
    np.testing.assert_array_equal(processed, image)


def test_pdf_dpi_changes_actual_rendered_resolution_with_filters_disabled(tmp_path):
    source = tmp_path / "dpi.pdf"
    with fitz.open() as document:
        document.new_page(width=144, height=96)
        document.save(source)
    for dpi, expected_size in [(150, (300, 200)), (300, (600, 400))]:
        engine = make_engine("tesseract", enabled=False, dpi=dpi)
        image = next(oe._iter_pages_as_images(str(source), engine.dpi))
        assert image.size == expected_size

