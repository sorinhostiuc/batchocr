"""Affine document geometry shared by preprocessing, OCR and preview.

Matrices map pixel *edges*: the page rectangle is (0, 0, width, height).
OpenCV warpAffine matrices use pixel centres at integer coordinates; use
``pixel_center_matrix_to_edges`` before storing those matrices here.
"""
from __future__ import annotations

import math


def identity_matrix() -> list[list[float]]:
    return [[1.0, 0.0, 0.0], [0.0, 1.0, 0.0], [0.0, 0.0, 1.0]]


def normalize_matrix(matrix) -> list[list[float]]:
    try:
        rows = [[float(v) for v in row] for row in matrix]
    except (TypeError, ValueError, OverflowError) as exc:
        raise ValueError("Invalid affine transform") from exc
    if len(rows) == 2 and all(len(row) == 3 for row in rows):
        rows.append([0.0, 0.0, 1.0])
    if len(rows) != 3 or any(len(row) != 3 for row in rows):
        raise ValueError("Affine transform must be 3x3 or 2x3")
    if not all(math.isfinite(v) for row in rows for v in row):
        raise ValueError("Affine transform contains a non-finite value")
    if any(abs(a - b) > 1e-10 for a, b in zip(rows[2], (0.0, 0.0, 1.0))):
        raise ValueError("Only affine transforms are supported")
    if abs(rows[0][0] * rows[1][1] - rows[0][1] * rows[1][0]) < 1e-12:
        raise ValueError("Affine transform is singular")
    return rows


def compose_matrices(after, before) -> list[list[float]]:
    """Return the transform that applies ``before``, then ``after``."""
    a, b = normalize_matrix(after), normalize_matrix(before)
    return [[sum(a[i][k] * b[k][j] for k in range(3)) for j in range(3)] for i in range(3)]


def invert_matrix(matrix) -> list[list[float]]:
    m = normalize_matrix(matrix)
    a, b, c = m[0]
    d, e, f = m[1]
    det = a * e - b * d
    return [
        [e / det, -b / det, (b * f - e * c) / det],
        [-d / det, a / det, (d * c - a * f) / det],
        [0.0, 0.0, 1.0],
    ]


def transform_points(points, matrix) -> list[list[float]]:
    m = normalize_matrix(matrix)
    output = []
    for point in points:
        if len(point) != 2:
            raise ValueError("A point must contain x and y")
        x, y = map(float, point)
        if not math.isfinite(x) or not math.isfinite(y):
            raise ValueError("A point contains a non-finite value")
        output.append([m[0][0] * x + m[0][1] * y + m[0][2], m[1][0] * x + m[1][1] * y + m[1][2]])
    return output


def transform_bbox(bbox, matrix, clip_size=None) -> list[float]:
    """Map xywh through all four corners and return its bounding rectangle."""
    if len(bbox) != 4:
        raise ValueError("A bounding box must contain x, y, width, height")
    x, y, width, height = map(float, bbox)
    if not all(math.isfinite(v) for v in (x, y, width, height)) or width < 0 or height < 0:
        raise ValueError("Invalid bounding box")
    corners = transform_points(((x, y), (x + width, y), (x + width, y + height), (x, y + height)), matrix)
    left, top = min(p[0] for p in corners), min(p[1] for p in corners)
    right, bottom = max(p[0] for p in corners), max(p[1] for p in corners)
    if clip_size is not None:
        w, h = map(float, clip_size)
        if not math.isfinite(w) or not math.isfinite(h) or w <= 0 or h <= 0:
            raise ValueError("Invalid clipping size")
        left, right = max(0.0, min(w, left)), max(0.0, min(w, right))
        top, bottom = max(0.0, min(h, top)), max(0.0, min(h, bottom))
    return [left, top, max(0.0, right - left), max(0.0, bottom - top)]


def transform_region(region: dict, matrix, clip_size=None) -> dict:
    result = dict(region)
    box = [region.get(key, 0) for key in ("x", "y", "w", "h")]
    result.update(zip(("x", "y", "w", "h"), transform_bbox(box, matrix, clip_size)))
    return result


def matrix_for_rotation(width, height, degrees) -> list[list[float]]:
    """Return the edge-coordinate matrix for an expanded clockwise rotation."""
    width, height, degrees = float(width), float(height), float(degrees)
    if not all(math.isfinite(value) for value in (width, height, degrees)) or width <= 0 or height <= 0:
        raise ValueError("Invalid rotation size or angle")
    angle = degrees % 360
    matrices = {
        0.0: identity_matrix(),
        90.0: [[0.0, -1.0, height], [1.0, 0.0, 0.0], [0.0, 0.0, 1.0]],
        180.0: [[-1.0, 0.0, width], [0.0, -1.0, height], [0.0, 0.0, 1.0]],
        270.0: [[0.0, 1.0, 0.0], [-1.0, 0.0, width], [0.0, 0.0, 1.0]],
    }
    if angle not in matrices:
        raise ValueError("Page rotation must be a multiple of 90 degrees")
    return matrices[angle]


def transform_normalized_region(region: dict, matrix, source_size, target_size, clip=True) -> dict:
    """Map a percent region, retaining its four corners for lossless round trips.

    ``quad`` is ordered TL, TR, BR, BL in the original selection space. Its
    transformed vertices may lie outside the target; only the display bbox is
    clipped. Keeping the vertices prevents envelope growth after deskew and
    inverse deskew when a region is edited more than once.
    """
    source_w, source_h = map(float, source_size)
    target_w, target_h = map(float, target_size)
    if not all(math.isfinite(v) and v > 0 for v in (source_w, source_h, target_w, target_h)):
        raise ValueError("Invalid region image dimensions")
    quad = region.get("quad")
    if quad is not None:
        if not isinstance(quad, (list, tuple)) or len(quad) != 4:
            raise ValueError("A normalized region quad must contain four points")
        if any(not isinstance(p, (list, tuple)) or len(p) != 2 for p in quad):
            raise ValueError("A normalized region quad must contain x/y point pairs")
        source_points = [[float(p[0]) * source_w / 100.0, float(p[1]) * source_h / 100.0] for p in quad]
    else:
        x, y, w, h = [float(region.get(key, 0)) for key in ("x", "y", "w", "h")]
        if w < 0 or h < 0:
            raise ValueError("Invalid normalized region")
        source_points = [[px * source_w / 100.0, py * source_h / 100.0] for px, py in ((x, y), (x + w, y), (x + w, y + h), (x, y + h))]
    points = transform_points(source_points, matrix)
    x0, y0 = min(p[0] for p in points), min(p[1] for p in points)
    x1, y1 = max(p[0] for p in points), max(p[1] for p in points)
    if clip:
        x0, x1 = max(0.0, min(target_w, x0)), max(0.0, min(target_w, x1))
        y0, y1 = max(0.0, min(target_h, y0)), max(0.0, min(target_h, y1))
    result = dict(region)
    result.update(
        x=x0 * 100.0 / target_w, y=y0 * 100.0 / target_h,
        w=(x1 - x0) * 100.0 / target_w, h=(y1 - y0) * 100.0 / target_h,
        quad=[[x * 100.0 / target_w, y * 100.0 / target_h] for x, y in points],
    )
    return result


def pixel_center_matrix_to_edges(matrix) -> list[list[float]]:
    """Translate OpenCV integer-centre coordinates to bounding-box edges."""
    to_centres = [[1, 0, -0.5], [0, 1, -0.5], [0, 0, 1]]
    to_edges = [[1, 0, 0.5], [0, 1, 0.5], [0, 0, 1]]
    return compose_matrices(to_edges, compose_matrices(matrix, to_centres))


def image_geometry(image) -> tuple[tuple[int, int], list[list[float]]]:
    """Return original raster dimensions and its mapping to the current image.

    Legacy transformed images without mapping are rejected, so callers cannot
    accidentally mark unknown coordinates as mapped to the source.
    """
    info = getattr(image, "info", {}) or {}
    matrix = info.get("batchocr_source_to_image")
    size = info.get("batchocr_source_size")
    if matrix is None and size is None:
        if info.get("batchocr_geometry_transformed"):
            raise ValueError("Transformed image is missing its source geometry")
        return tuple(image.size), identity_matrix()
    if matrix is None or not isinstance(size, (list, tuple)) or len(size) != 2:
        raise ValueError("Incomplete source geometry")
    try:
        w, h = (float(v) for v in size)
        if not all(math.isfinite(v) and v > 0 and int(v) == v for v in (w, h)):
            raise ValueError("Invalid source image size")
    except (TypeError, ValueError, OverflowError) as exc:
        raise ValueError("Invalid source image size") from exc
    return (int(w), int(h)), normalize_matrix(matrix)
