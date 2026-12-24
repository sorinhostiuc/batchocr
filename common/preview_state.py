"""Shared page selections for separate WebView windows and application restarts."""
from __future__ import annotations

import json
import os
import threading

from .runtime_paths import runtime_path, write_json_atomic

_LOCK = threading.RLock()
_WRITE_ERRORS = {}


def _key(path):
    if not isinstance(path, str) or not path.strip():
        raise ValueError("Calea documentului este goală")
    return os.path.normcase(os.path.abspath(path))


def normalize_state(state):
    if not isinstance(state, dict):
        raise ValueError("Selecția paginilor trebuie să fie un obiect")
    pages = state.get("includedPages")
    if pages is not None:
        if not isinstance(pages, list) or any(type(page) is not int or page < 1 for page in pages):
            raise ValueError("Paginile selectate trebuie să fie numere întregi pozitive")
        pages = sorted(set(pages))
    raw_rotations = state.get("rotations", {})
    if not isinstance(raw_rotations, dict):
        raise ValueError("Rotațiile trebuie să fie un obiect")
    rotations = {}
    for page, degrees in raw_rotations.items():
        if not str(page).isdigit() or int(page) < 1 or type(degrees) not in (int, float) or degrees % 90:
            raise ValueError("Rotațiile necesită pagini pozitive și multipli de 90 de grade")
        degrees = int(degrees) % 360
        if degrees:
            rotations[str(int(page))] = degrees
    return {"includedPages": pages, "rotations": rotations}


def _read():
    path = runtime_path("preview_state.json")
    if not path.exists():
        return {}
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError("Fișierul selecțiilor de pagini este invalid")
    return data


def load_state(path):
    with _LOCK:
        key = _key(path)
        error = _WRITE_ERRORS.get((str(runtime_path("preview_state.json")), key))
        if error:
            raise RuntimeError(f"Ultima selecție de pagini nu a fost salvată: {error}")
        data = _read()
        return {"found": key in data, "state": normalize_state(data.get(key, {}))}


def save_state(path, state):
    normalized = normalize_state(state)
    with _LOCK:
        target = runtime_path("preview_state.json")
        key = _key(path)
        try:
            data = _read()
            data[key] = normalized
            write_json_atomic(target, data)
        except Exception as exc:
            _WRITE_ERRORS[(str(target), key)] = str(exc)
            raise
        _WRITE_ERRORS.pop((str(target), key), None)
    return normalized
