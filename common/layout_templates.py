"""Storage and validation for imported OCR layout templates."""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from .runtime_paths import runtime_path, write_json_atomic

REQUIRED_FIELDS = (
    "template_id",
    "coordinate_system",
    "region_classes",
    "reading_order",
    "ocr_strategy",
)


def _layout_template_path() -> Path:
    return runtime_path("layout_templates.json")


LAYOUT_TEMPLATE_PATH = _layout_template_path()


def _read_templates() -> dict[str, dict]:
    if not LAYOUT_TEMPLATE_PATH.exists():
        return {}
    try:
        data = json.loads(LAYOUT_TEMPLATE_PATH.read_text(encoding="utf-8"))
    except Exception:
        return {}
    if not isinstance(data, dict):
        return {}
    return {
        str(template_id): value
        for template_id, value in data.items()
        if isinstance(value, dict)
    }


def _write_templates(templates: dict[str, dict]) -> None:
    write_json_atomic(LAYOUT_TEMPLATE_PATH, templates)


def _validate_template(data: Any) -> dict:
    if not isinstance(data, dict):
        raise ValueError("Template-ul layout trebuie să fie un obiect JSON")
    for field in REQUIRED_FIELDS:
        if field not in data:
            raise ValueError(f"Template-ul layout nu conține câmpul obligatoriu `{field}`")
    template_id = str(data.get("template_id") or "").strip()
    if not template_id:
        raise ValueError("Template-ul layout are `template_id` gol")
    coord = data.get("coordinate_system")
    if not isinstance(coord, dict):
        raise ValueError("Template-ul layout are `coordinate_system` invalid")
    unit = str(coord.get("unit") or "").strip()
    if unit and unit not in {"pdf_points", "percent", "percentage", "px", "pixels"}:
        raise ValueError(f"Coordinate system nesuportat: {unit}")
    if not isinstance(data.get("region_classes"), list):
        raise ValueError("Template-ul layout are `region_classes` invalid")
    if not isinstance(data.get("reading_order"), dict):
        raise ValueError("Template-ul layout are `reading_order` invalid")
    if not isinstance(data.get("ocr_strategy"), dict):
        raise ValueError("Template-ul layout are `ocr_strategy` invalid")
    return data


def list_layout_templates() -> dict[str, dict]:
    return _read_templates()


def delete_layout_template(template_id: str) -> dict[str, dict]:
    templates = _read_templates()
    templates.pop(str(template_id or ""), None)
    _write_templates(templates)
    return templates


def get_layout_template(template_id: str) -> dict | None:
    entry = _read_templates().get(str(template_id or ""))
    if not isinstance(entry, dict):
        return None
    template = entry.get("template")
    return template if isinstance(template, dict) else None


def import_layout_template(path: str | Path) -> dict:
    src = Path(path)
    try:
        data = json.loads(src.read_text(encoding="utf-8"))
    except json.JSONDecodeError as e:
        raise ValueError(f"JSON invalid: {e}") from e
    except OSError as e:
        raise ValueError(f"Nu pot citi template-ul layout: {e}") from e

    template = _validate_template(data)
    template_id = str(template["template_id"]).strip()
    profile_name = src.stem or template_id
    templates = _read_templates()
    templates[template_id] = {
        "name": profile_name,
        "sourcePath": str(src),
        "template": template,
    }
    _write_templates(templates)
    return {
        "template_id": template_id,
        "profile_name": profile_name,
        "templates": templates,
    }
