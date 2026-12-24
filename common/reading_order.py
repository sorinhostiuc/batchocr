from __future__ import annotations

from dataclasses import dataclass
from statistics import median
from typing import Any


@dataclass(frozen=True)
class _BoxedItem:
    item: Any
    index: int
    x: float
    y: float
    w: float
    h: float
    text: str
    kind: str

    @property
    def right(self) -> float:
        return self.x + self.w

    @property
    def bottom(self) -> float:
        return self.y + self.h

    @property
    def cx(self) -> float:
        return self.x + self.w / 2.0


@dataclass(frozen=True)
class _ColumnLayout:
    count: int
    split_x: float | None = None


_NON_TEXT_KINDS = {"figure", "image", "picture", "stamp"}


def detect_column_count(items: list[Any], page_width: float, page_height: float | None = None) -> int:
    """Return 1 or 2 for the dominant readable layout of the supplied items."""
    boxes = _coerce_items(items)
    page_width = _effective_page_width(boxes, page_width)
    return _detect_columns(boxes, page_width).count


def order_layout_items(items: list[Any], page_width: float, page_height: float | None = None) -> list[Any]:
    """Order OCR/layout items in human reading order.

    Input items must expose a [x, y, w, h] bbox, either as dict["bbox"] or
    item.bbox. The return value contains the original item objects.
    """
    if len(items) <= 1:
        return list(items)

    boxes = _coerce_items(items)
    if len(boxes) != len(items):
        return _plain_yx_order(items)

    page_width = _effective_page_width(boxes, page_width)
    layout = _detect_columns(boxes, page_width)
    if layout.count < 2 or layout.split_x is None:
        return [box.item for box in _sort_yx(boxes)]

    ordered: list[_BoxedItem] = []
    segment: list[_BoxedItem] = []

    def flush_segment() -> None:
        if not segment:
            return
        seg_layout = _detect_columns(segment, page_width)
        if seg_layout.count >= 2 and seg_layout.split_x is not None:
            ordered.extend(_sort_columns(segment, seg_layout.split_x))
        elif _has_both_columns(segment, layout.split_x):
            ordered.extend(_sort_columns(segment, layout.split_x))
        else:
            ordered.extend(_sort_yx(segment))
        segment.clear()

    for box in _sort_yx(boxes):
        if _is_spanning_separator(box, layout.split_x, page_width):
            flush_segment()
            ordered.append(box)
        else:
            segment.append(box)
    flush_segment()

    return [box.item for box in ordered]


def _coerce_items(items: list[Any]) -> list[_BoxedItem]:
    boxes: list[_BoxedItem] = []
    for index, item in enumerate(items):
        bbox = _bbox_from_item(item)
        if bbox is None:
            continue
        x, y, w, h = bbox
        if w <= 0 or h <= 0:
            continue
        boxes.append(_BoxedItem(
            item=item,
            index=index,
            x=float(x),
            y=float(y),
            w=float(w),
            h=float(h),
            text=_text_from_item(item),
            kind=_kind_from_item(item),
        ))
    return boxes


def _bbox_from_item(item: Any) -> tuple[float, float, float, float] | None:
    raw = None
    if isinstance(item, dict):
        raw = item.get("bbox")
        if raw is None and all(key in item for key in ("x", "y", "w", "h")):
            raw = [item.get("x"), item.get("y"), item.get("w"), item.get("h")]
    else:
        raw = getattr(item, "bbox", None)
    if not isinstance(raw, (list, tuple)) or len(raw) < 4:
        return None
    try:
        x, y, w, h = [float(v) for v in raw[:4]]
    except (TypeError, ValueError):
        return None
    return x, y, w, h


def _text_from_item(item: Any) -> str:
    if isinstance(item, dict):
        return str(item.get("text") or "")
    return str(getattr(item, "text", "") or "")


def _kind_from_item(item: Any) -> str:
    if isinstance(item, dict):
        return str(item.get("kind") or item.get("label") or item.get("category") or "").lower().replace("_", "-")
    return str(getattr(item, "kind", "") or getattr(item, "label", "") or "").lower().replace("_", "-")


def _effective_page_width(boxes: list[_BoxedItem], page_width: float) -> float:
    try:
        width = float(page_width or 0)
    except (TypeError, ValueError):
        width = 0.0
    max_right = max((box.right for box in boxes), default=0.0)
    return max(1.0, width, max_right)


def _detect_columns(boxes: list[_BoxedItem], page_width: float) -> _ColumnLayout:
    candidates = [
        box for box in boxes
        if _is_column_candidate(box, page_width)
    ]
    if len(candidates) < 6:
        return _ColumnLayout(1)

    mid = page_width / 2.0
    left = [box for box in candidates if box.cx < mid]
    right = [box for box in candidates if box.cx >= mid]
    if min(len(left), len(right)) < 3:
        return _ColumnLayout(1)
    if min(len(left), len(right)) / max(len(left), len(right)) < 0.16:
        return _ColumnLayout(1)

    left_right = median([box.right for box in left])
    right_left = median([box.x for box in right])
    left_center = median([box.cx for box in left])
    right_center = median([box.cx for box in right])
    gutter = right_left - left_right
    center_gap = right_center - left_center

    if gutter < max(12.0, page_width * 0.015) and center_gap < page_width * 0.25:
        return _ColumnLayout(1)

    if right_left > left_right:
        split_x = (left_right + right_left) / 2.0
    else:
        split_x = mid

    crossing = [
        box for box in candidates
        if box.x < split_x < box.right and box.w < page_width * 0.62
    ]
    if len(crossing) > max(2, len(candidates) // 4):
        return _ColumnLayout(1)

    return _ColumnLayout(2, split_x)


def _is_column_candidate(box: _BoxedItem, page_width: float) -> bool:
    if not box.text.strip():
        return False
    if box.kind in _NON_TEXT_KINDS:
        return False
    if box.w <= 0 or box.w > page_width * 0.58:
        return False
    mid = page_width / 2.0
    if box.x < mid < box.right and box.w > page_width * 0.22:
        return False
    if box.x < 0 or box.x > page_width * 0.95:
        return False
    return True


def _is_spanning_separator(box: _BoxedItem, split_x: float, page_width: float) -> bool:
    crosses_split = box.x < split_x < box.right
    near_gutter_center = abs(box.cx - split_x) <= page_width * 0.16
    if box.kind in {"table", "heading", "title", "section-header"} and crosses_split and near_gutter_center:
        return True
    if box.w >= page_width * 0.62:
        return True
    if crosses_split and near_gutter_center and box.w >= page_width * 0.28:
        return True
    return False


def _has_both_columns(boxes: list[_BoxedItem], split_x: float) -> bool:
    left = sum(1 for box in boxes if box.cx < split_x)
    right = len(boxes) - left
    return left >= 1 and right >= 1


def _sort_yx(boxes: list[_BoxedItem]) -> list[_BoxedItem]:
    if not boxes:
        return []
    heights = sorted(max(1.0, box.h) for box in boxes)
    median_h = heights[len(heights) // 2]
    y_bucket = max(4.0, median_h * 0.45)
    return sorted(boxes, key=lambda box: (round(box.y / y_bucket), box.y, box.x, box.index))


def _sort_columns(boxes: list[_BoxedItem], split_x: float) -> list[_BoxedItem]:
    left = [box for box in boxes if box.cx < split_x]
    right = [box for box in boxes if box.cx >= split_x]
    return _sort_yx(left) + _sort_yx(right)


def _plain_yx_order(items: list[Any]) -> list[Any]:
    def key(item: Any) -> tuple[float, float]:
        bbox = _bbox_from_item(item)
        if bbox is None:
            return (0.0, 0.0)
        return (bbox[1], bbox[0])

    return sorted(items, key=key)
