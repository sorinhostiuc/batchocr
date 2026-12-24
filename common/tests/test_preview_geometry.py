import base64
import io
import json
from types import SimpleNamespace

import fitz
import numpy as np
import pytest
from PIL import Image

from common import preprocessing as pp
from common import preview_service as preview
from common.geometry import (
    compose_matrices, image_geometry, invert_matrix, matrix_for_rotation,
    transform_bbox, transform_normalized_region, transform_points,
)


def decode(payload):
    return Image.open(io.BytesIO(base64.b64decode(payload["data_uri"].split(",", 1)[1]))).convert("RGB")


def dark_bounds(image):
    ys, xs = np.where(np.asarray(image.convert("L")) < 128)
    return [float(xs.min()), float(ys.min()), float(xs.max() - xs.min() + 1), float(ys.max() - ys.min() + 1)]


@pytest.fixture
def input_image(tmp_path):
    pixels = np.full((120, 200), 255, dtype=np.uint8)
    pixels[30:50, 60:100] = 0
    path = tmp_path / "original.png"
    Image.fromarray(pixels).save(path)
    return path


@pytest.fixture
def no_columns(monkeypatch):
    monkeypatch.setattr(pp, "detect_column_regions", lambda *_: [])


@pytest.mark.parametrize("degrees", [0, 90, 180, 270])
@pytest.mark.parametrize("format", ["image", "pdf", "rotated_pdf"])
def test_preview_render_geometry_matches_pixels_for_non_square_pages(input_image, tmp_path, degrees, format):
    path = input_image
    if format != "image":
        path = tmp_path / "original.pdf"
        with fitz.open() as doc:
            page = doc.new_page(width=200, height=120)
            page.draw_rect(fitz.Rect(60, 30, 100, 50), color=None, fill=(0, 0, 0))
            if format == "rotated_pdf":
                page.set_rotation(90)
            doc.save(path)
    source = preview.render_page_image(str(path), 1, 0, 72)
    rendered = preview.render_page_image(str(path), 1, degrees, 72)
    source_size, matrix = image_geometry(rendered)
    assert source_size == source.size
    assert np.asarray(matrix) == pytest.approx(np.asarray(matrix_for_rotation(*source.size, degrees)))
    assert dark_bounds(rendered) == pytest.approx(transform_bbox(dark_bounds(source), matrix), abs=1.0)


@pytest.mark.parametrize("degrees", [90, 180, 270])
def test_preview_manual_masks_remain_on_original_page_when_user_rotates(input_image, degrees, no_columns):
    region = {"x": 29, "y": 24, "w": 22, "h": 19, "source": "manual", "type": "figure", "action": "remove"}
    sidecar = input_image.with_suffix(".png.prepregions.json")
    sidecar.write_text(json.dumps({"regions": {"1": [region]}}), encoding="utf-8")
    result = preview.render_preprocessing_preview(str(input_image), rotation=degrees, preprocessing_options={"enabled": False})
    assert result["manual_regions"] == [region]
    assert result["geometry"]["source_size"] == [200, 120]
    assert np.min(np.asarray(decode(result["processed"]))) == 255
    assert np.min(np.asarray(decode(result["original"]))) == 0


def test_preview_detected_regions_and_quads_compose_user_rotation_crop_deskew_upscale(tmp_path, monkeypatch, no_columns):
    pixels = np.full((200, 240), 255, dtype=np.uint8)
    pixels[:10, :] = 0
    pixels[:, :14] = 0
    pixels[70:100, 80:150] = 0
    path = tmp_path / "cropped.png"
    Image.fromarray(pixels).save(path)
    user_matrix = matrix_for_rotation(240, 200, 90)
    source_box = [80, 70, 70, 30]
    displayed_box = transform_bbox(source_box, user_matrix)
    detected = SimpleNamespace(to_dict=lambda: dict(zip(("x", "y", "w", "h"), displayed_box)))
    monkeypatch.setattr(pp, "detect_table_regions", lambda *_: [detected])
    monkeypatch.setattr(pp, "_hough_rotation_angle", lambda *_: 2.0)
    result = preview.render_preprocessing_preview(str(path), rotation=90, preprocessing_options={
        "enabled": True, "autoCrop": True, "autoRotate": False, "deskew": True,
        "binarize": False, "denoise": False, "upscale": 1.75, "tableDetect": True,
    })
    geometry = result["geometry"]
    assert geometry["source_size"] == [240, 200]
    original_to_processed = compose_matrices(geometry["source_to_processed"], invert_matrix(user_matrix))
    x, y, w, h = displayed_box
    expected_quad = transform_points([[x, y], [x+w, y], [x+w, y+h], [x, y+h]], original_to_processed)
    region = result["table_regions"][0]
    assert np.asarray(region["quad"]) == pytest.approx(np.asarray(expected_quad))
    assert [region[key] for key in ("x", "y", "w", "h")] == pytest.approx(transform_bbox(source_box, geometry["source_to_processed"]))
    actual = dark_bounds(decode(result["processed"]))
    assert actual == pytest.approx([region[key] for key in ("x", "y", "w", "h")], abs=2.0)
    normalized = {**region, **dict(zip(("x", "y", "w", "h"), [region["x"]*100/geometry["processed_size"][0], region["y"]*100/geometry["processed_size"][1], region["w"]*100/geometry["processed_size"][0], region["h"]*100/geometry["processed_size"][1]])),
                  "quad": [[x*100/geometry["processed_size"][0], y*100/geometry["processed_size"][1]] for x, y in region["quad"]]}
    restored = transform_normalized_region(normalized, invert_matrix(geometry["source_to_processed"]), geometry["processed_size"], geometry["source_size"])
    assert [restored[key] for key in ("x", "y", "w", "h")] == pytest.approx([80/2.4, 35, 70/2.4, 15])


@pytest.mark.parametrize("enabled", [False, True])
def test_preview_calls_stamp_removal_with_detected_regions_and_preserves_geometry(input_image, monkeypatch, no_columns, enabled):
    region = SimpleNamespace(x=60, y=30, w=40, h=20)
    called = []
    monkeypatch.setattr(pp, "detect_stamp_regions", lambda image: [region])
    def remove_stamps(image, regions):
        called.append(regions)
        cleaned = image.copy()
        cleaned.paste("white", (60, 30, 100, 50))
        return cleaned
    monkeypatch.setattr(pp, "remove_stamps", remove_stamps)
    result = preview.render_preprocessing_preview(str(input_image), preprocessing_options={
        "enabled": enabled,
        "removeStamps": True, "deskew": False, "autoRotate": False, "binarize": False, "denoise": False,
    })
    assert called == [[region]]
    assert np.min(np.asarray(decode(result["processed"]))) == 255
    assert result["geometry"]["source_size"] == [200, 120]


@pytest.mark.parametrize("content", ["{not-json", "[]", '{"regions":[]}', '{"regions":{"1":{}}}'])
def test_preview_reports_corrupted_manual_regions(input_image, no_columns, content):
    input_image.with_suffix(".png.prepregions.json").write_text(content, encoding="utf-8")
    with pytest.raises(ValueError, match="zonele manuale"):
        preview.render_preprocessing_preview(str(input_image), preprocessing_options={"enabled": False})


def test_preview_rejects_unsupported_arbitrary_rotation(input_image):
    with pytest.raises(ValueError, match="90"):
        preview.render_page_image(str(input_image), 1, 45)


def test_preview_accepts_zero_adaptive_threshold_offset(input_image, monkeypatch, no_columns):
    captured = {}
    def preprocess(image, **options):
        captured.update(options)
        return image
    monkeypatch.setattr(preview, "preprocess_for_ocr", preprocess)
    preview.render_preprocessing_preview(str(input_image), preprocessing_options={"adaptiveC": 0})
    assert captured["adaptive_c"] == 0


def test_stamp_cleanup_errors_are_reported_instead_of_showing_unmodified_preview(input_image, monkeypatch):
    def broken_detection(image):
        raise RuntimeError("stamp detector failed")
    monkeypatch.setattr(pp, "detect_stamp_regions", broken_detection)
    with pytest.raises(RuntimeError, match="stamp detector"):
        preview.render_preprocessing_preview(str(input_image), preprocessing_options={"removeStamps": True})


@pytest.mark.parametrize("duplex,page,expected", [("even180", 2, 180), ("even180", 1, 0), ("odd180", 1, 180), ("odd180", 2, 0)])
def test_duplex_preview_changes_actual_pixels_with_filters_disabled(tmp_path, no_columns, duplex, page, expected):
    pixels = np.full((120,200), 255, dtype=np.uint8)
    pixels[30:50,60:100] = 0
    image = Image.fromarray(pixels)
    path = tmp_path / "duplex.tiff"
    image.save(path, save_all=True, append_images=[image.copy()])
    result = preview.render_preprocessing_preview(str(path), page, preprocessing_options={"enabled": False, "duplexRotate": duplex})
    assert dark_bounds(decode(result["processed"])) == pytest.approx(transform_bbox([60,30,40,20], matrix_for_rotation(200,120,expected)))
