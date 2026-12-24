"""Hot-folder configuration and state for BatchOCR.

The watcher lives in Api because it needs to start BatchProcessor jobs and
surface status to the UI. This module keeps portable JSON config/state helpers
and stable-file discovery.
"""
from __future__ import annotations

import json
import time
from pathlib import Path

from .batch_processor import discover_files
from .runtime_paths import runtime_path, write_json_atomic
from .settings_security import strip_sensitive_settings


CONFIG_PATH = runtime_path("hot_folders.json")
STATE_PATH = runtime_path("hot_folders_state.json")


DEFAULT_CONFIG: dict = {
    "enabled": False,
    "folders": [],
    "destDir": "",
    "interval": 10,
    "settleSeconds": 8,
    "settings": {},
}


def _read_json(path: Path, fallback: dict) -> dict:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return dict(fallback)
    return data if isinstance(data, dict) else dict(fallback)


def _write_json(path: Path, data: dict) -> None:
    write_json_atomic(path, data)


def _folder_list(value) -> list[str]:
    if isinstance(value, (str, Path)):
        value = [value]
    if not isinstance(value, (list, tuple)):
        return []
    return [str(p) for p in value if isinstance(p, (str, Path)) and str(p).strip()]


def load_config() -> dict:
    cfg = dict(DEFAULT_CONFIG)
    stored = _read_json(CONFIG_PATH, {})
    safe_stored = strip_sensitive_settings(stored)
    if safe_stored != stored:
        _write_json(CONFIG_PATH, safe_stored)
    cfg.update(safe_stored)
    cfg["folders"] = _folder_list(cfg.get("folders"))
    try:
        cfg["interval"] = max(3, min(3600, int(cfg.get("interval", 10))))
    except (TypeError, ValueError):
        cfg["interval"] = DEFAULT_CONFIG["interval"]
    try:
        cfg["settleSeconds"] = max(1, min(3600, int(cfg.get("settleSeconds", 8))))
    except (TypeError, ValueError):
        cfg["settleSeconds"] = DEFAULT_CONFIG["settleSeconds"]
    if not isinstance(cfg.get("settings"), dict):
        cfg["settings"] = {}
    cfg["enabled"] = bool(cfg.get("enabled", False))
    return cfg


def save_config(config: dict) -> dict:
    cfg = dict(DEFAULT_CONFIG)
    cfg.update(strip_sensitive_settings(config or {}))
    cfg["enabled"] = bool(cfg.get("enabled", False))
    cfg["folders"] = _folder_list(cfg.get("folders"))
    if not isinstance(cfg.get("settings"), dict):
        cfg["settings"] = {}
    _write_json(CONFIG_PATH, cfg)
    return load_config()


def load_state() -> dict:
    state = _read_json(STATE_PATH, {"processed": {}})
    if not isinstance(state.get("processed"), dict):
        state["processed"] = {}
    return state


def save_state(state: dict) -> None:
    _write_json(STATE_PATH, state)


def signature(path: Path) -> str | None:
    try:
        st = path.stat()
    except OSError:
        return None
    return f"{st.st_mtime_ns}:{st.st_size}"


def discover_ready_files(config: dict, state: dict) -> list[str]:
    folders = [p for p in config.get("folders", []) if Path(p).exists()]
    if not folders:
        return []
    settings = config.get("settings") or {}
    input_kind = settings.get("inputKind", "both")
    input_kinds = ["pdf", "image"] if input_kind == "both" else [input_kind]
    files = discover_files(
        folders,
        config.get("destDir") or None,
        input_kinds,
    )
    processed = state.setdefault("processed", {})
    now = time.time()
    settle = int(config.get("settleSeconds", 8))
    ready: list[str] = []
    for item in files:
        path = item.path
        sig = signature(path)
        if not sig:
            continue
        try:
            age = now - path.stat().st_mtime
        except OSError:
            continue
        if age < settle:
            continue
        if processed.get(str(path)) == sig:
            continue
        ready.append(str(path))
    return ready


def mark_processed(paths: list[str], state: dict, signatures: dict[str, str] | None = None) -> None:
    processed = state.setdefault("processed", {})
    for raw in paths:
        key = str(Path(raw))
        sig = signatures.get(key) if signatures is not None else signature(Path(raw))
        if sig:
            processed[key] = sig
    save_state(state)
