import cv2
import numpy as np
import pytest
from PIL import Image

from common import preprocessing as pp
from common.geometry import (
    compose_matrices, identity_matrix, image_geometry, invert_matrix,
    matrix_for_rotation, transform_bbox, transform_points, transform_region,
    transform_normalized_region,
)


def minimal_preprocess(image, **kwargs):
    options = dict(deskew=False, binarize=False, denoise=False, auto_rotate=False)
    options.update(kwargs)
    return pp.preprocess_for_ocr(image, **options)


def black_box(array):
    ys, xs = np.where(array < 128)
    return [float(xs.min()), float(ys.min()), float(xs.max() - xs.min() + 1), float(ys.max() - ys.min() + 1)]


def assert_contains(outer, inner, tolerance=1.0):
    ox, oy, ow, oh = outer
    ix, iy, iw, ih = inner
    assert ox <= ix + tolerance
    assert oy <= iy + tolerance
    assert ox + ow >= ix + iw - tolerance
    assert oy + oh >= iy + ih - tolerance


@pytest.mark.parametrize("degrees", [90, 180, 270])
def test_rotation_matrix_tracks_actual_ink_edges(degrees, monkeypatch):
    image = np.full((120, 200), 255, dtype=np.uint8)
    image[30:50, 60:100] = 0
    monkeypatch.setattr(pp, "_AUTO_ROTATE_DISABLED", False)
    monkeypatch.setattr(pp, "_detect_orientation_onnx", lambda *_: degrees)
    rotated, matrix = pp._auto_rotate(image, cv2, return_transform=True)
    expected = transform_bbox([60, 30, 40, 20], matrix)
    assert black_box(rotated) == pytest.approx(expected)
    assert transform_bbox(expected, invert_matrix(matrix)) == pytest.approx([60, 30, 40, 20])
    # Existing callers still receive an array.
    assert isinstance(pp._auto_rotate(image, cv2), np.ndarray)


def test_crop_records_translation_and_preserves_inverse():
    image = np.full((200, 240), 255, dtype=np.uint8)
    image[:10, :] = 0
    image[:, :14] = 0
    image[60:80, 70:120] = 0
    processed = minimal_preprocess(Image.fromarray(image), auto_crop=True)
    source_size, matrix = image_geometry(processed)
    assert source_size == (240, 200)
    assert processed.size == (224, 188)
    assert transform_bbox([70, 60, 50, 20], matrix) == pytest.approx(black_box(np.asarray(processed)))
    assert transform_bbox(black_box(np.asarray(processed)), invert_matrix(matrix)) == pytest.approx([70, 60, 50, 20])


@pytest.mark.parametrize("angle", [-3.0, 2.5])
def test_deskew_matrix_tracks_pixels_and_exact_corner_inverse(angle, monkeypatch):
    image = np.full((240, 300), 255, dtype=np.uint8)
    image[80:105, 110:190] = 0
    monkeypatch.setattr(pp, "_hough_rotation_angle", lambda *_: angle)
    processed = minimal_preprocess(Image.fromarray(image), deskew=True)
    _, matrix = image_geometry(processed)
    mapped = transform_bbox([110, 80, 80, 25], matrix)
    assert_contains(mapped, black_box(np.asarray(processed)))
    corners = [[110, 80], [190, 80], [190, 105], [110, 105]]
    restored = transform_points(transform_points(corners, matrix), invert_matrix(matrix))
    assert np.asarray(restored) == pytest.approx(np.asarray(corners), abs=1e-8)


def test_combined_crop_rotate_deskew_upscale_has_one_invertible_mapping(monkeypatch):
    image = np.full((200, 240), 255, dtype=np.uint8)
    image[:10, :] = 0
    image[:, :14] = 0
    image[70:100, 80:150] = 0
    monkeypatch.setattr(pp, "_AUTO_ROTATE_DISABLED", False)
    monkeypatch.setattr(pp, "_detect_orientation_onnx", lambda *_: 90)
    monkeypatch.setattr(pp, "_hough_rotation_angle", lambda *_: 2.0)
    processed = minimal_preprocess(Image.fromarray(image), auto_crop=True, auto_rotate=True, deskew=True, upscale=1.75)
    source_size, matrix = image_geometry(processed)
    assert source_size == (240, 200)
    assert processed.size == (329, 392)
    assert processed.info["batchocr_geometry_transformed"]
    assert_contains(transform_bbox([80, 70, 70, 30], matrix), black_box(np.asarray(processed)), tolerance=1.5)
    points = [[80, 70], [150, 70], [150, 100], [80, 100]]
    restored = transform_points(transform_points(points, matrix), invert_matrix(matrix))
    assert np.asarray(restored) == pytest.approx(np.asarray(points), abs=1e-8)


def test_second_preprocess_composes_with_existing_geometry():
    original = Image.new("L", (101, 203), "white")
    once = minimal_preprocess(original, upscale=1.3)
    twice = minimal_preprocess(once, upscale=1.7)
    source_size, matrix = image_geometry(twice)
    assert source_size == original.size
    assert transform_bbox([0, 0, 101, 203], matrix) == pytest.approx([0, 0, *twice.size])


def test_noop_keeps_identity_and_missing_geometry_is_conservative():
    original = Image.new("RGB", (80, 120), "white")
    processed = minimal_preprocess(original)
    assert image_geometry(processed) == ((80, 120), identity_matrix())
    assert not processed.info["batchocr_geometry_transformed"]
    original.info["batchocr_geometry_transformed"] = True
    with pytest.raises(ValueError, match="missing"):
        image_geometry(original)


def test_region_forward_and_inverse_preserve_metadata():
    region = {"x": 10, "y": 20, "w": 25, "h": 10, "type": "table", "label": "test"}
    matrix = matrix_for_rotation(200, 100, 90)
    rotated = transform_normalized_region(region, matrix, (200, 100), (100, 200))
    assert {key: rotated[key] for key in region} == {"x": 70.0, "y": 10.0, "w": 10.0, "h": 25.0, "type": "table", "label": "test"}
    restored = transform_normalized_region(rotated, invert_matrix(matrix), (100, 200), (200, 100))
    assert {key: restored[key] for key in region} == region
    pixel = transform_region({"x": 20, "y": 10, "w": 30, "h": 15, "kind": "figure"}, matrix)
    assert pixel["kind"] == "figure"


@pytest.mark.parametrize("matrix", [
    [[0, 0, 0], [0, 0, 0], [0, 0, 1]],
    [[1, 0, float("nan")], [0, 1, 0], [0, 0, 1]],
    [[1, 0, 0], [0, 1, 0], [0.1, 0, 1]],
])
def test_corrupt_geometry_is_rejected(matrix):
    with pytest.raises(ValueError):
        invert_matrix(matrix)


def test_clipping_and_composition_apply_in_document_order():
    shift = [[1, 0, -20], [0, 1, -10], [0, 0, 1]]
    scale = [[2, 0, 0], [0, 3, 0], [0, 0, 1]]
    assert transform_bbox([10, 5, 40, 30], compose_matrices(scale, shift), (100, 100)) == [0, 0, 60, 75]


def test_normalized_quad_prevents_repeated_deskew_envelope_growth():
    matrix = [[0.9986295348, 0.0523359562, -6], [-0.0523359562, 0.9986295348, 8], [0, 0, 1]]
    region = {"x": 25, "y": 30, "w": 20, "h": 10, "rowLines": [50], "colLines": [30, 70]}
    for _ in range(5):
        mapped = transform_normalized_region(region, matrix, (300, 400), (300, 400))
        region = transform_normalized_region(mapped, invert_matrix(matrix), (300, 400), (300, 400))
    assert [region[key] for key in ("x", "y", "w", "h")] == pytest.approx([25, 30, 20, 10], abs=1e-7)
    assert region["rowLines"] == [50]
    assert region["colLines"] == [30, 70]


def test_region_detection_upscale_retains_actual_geometry(monkeypatch):
    monkeypatch.setattr(pp, "_detect_orientation_onnx", lambda *_: 90)
    monkeypatch.setattr(pp, "_AUTO_ROTATE_DISABLED", False)
    image, *_ = pp.preprocess_and_detect_tables(
        Image.new("L", (101, 203), "white"), deskew=False,
        denoise=False, binarize=False, upscale=1.3,
    )
    source_size, matrix = image_geometry(image)
    assert source_size == (101, 203)
    assert transform_bbox([0, 0, *source_size], matrix) == pytest.approx([0, 0, *image.size])


@pytest.mark.parametrize("scores,expected", [
    ([0.01, 0.97, 0.01, 0.01], 270),
    ([0.01, 0.01, 0.97, 0.01], 180),
    ([0.0, 0.0, 0.0, 8.0], 90),
    ([0.25, 0.25, 0.25, 0.25], None),
    ([float("nan"), 0, 0, 0], None),
    ([0.3, 0.7], None),
])
def test_orientation_confidence_accepts_probabilities_and_logits(monkeypatch, scores, expected):
    from types import SimpleNamespace
    session = SimpleNamespace(
        get_inputs=lambda: [SimpleNamespace(name="image")],
        run=lambda *_: [np.array([scores])],
    )
    monkeypatch.setattr(pp, "_ORI_ONNX_SESSION", session)
    assert pp._detect_orientation_onnx(np.full((120, 200), 255, dtype=np.uint8), cv2) == expected
