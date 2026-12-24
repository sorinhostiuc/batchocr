"""Sidecar JSON cache for preview data (per-page text + bboxes).

Layout:
    <dest_base.parent>/.batchocr_cache/<dest_base.stem>.json

Example:
    output = /home/user/out/folder/file          (dest_base, no ext)
    sidecar = /home/user/out/folder/.batchocr_cache/file.json
"""
from __future__ import annotations

import json
from pathlib import Path
from .runtime_paths import write_json_atomic

CACHE_DIRNAME = ".batchocr_cache"


def sidecar_path_for(dest_base: Path) -> Path:
    """`dest_base` is the per-file destination base (no extension)."""
    return dest_base.parent / CACHE_DIRNAME / (dest_base.name + ".json")


def write_sidecar(dest_base: Path, payload: dict) -> None:
    path = sidecar_path_for(dest_base)
    write_json_atomic(path, payload)


def read_sidecar(dest_base: Path) -> dict | None:
    path = sidecar_path_for(dest_base)
    if not path.exists():
        return None
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
        return payload if isinstance(payload, dict) else None
    except Exception:
        return None
