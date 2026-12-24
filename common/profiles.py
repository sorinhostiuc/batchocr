"""Portable BatchOCR processing profiles.

Profiles are intentionally simple JSON so they can be shared between the
platform-specific launchers through the common source folder.
"""
from __future__ import annotations

import json

from .ocr_engines import normalize_settings_for_v4
from .runtime_paths import runtime_path, write_json_atomic
from .settings_security import strip_sensitive_settings


def _profile_path():
    return runtime_path("profiles.json")


PROFILE_PATH = _profile_path()

DEFAULT_PROFILES: dict[str, dict] = {
    "Carte RO": {
        "engine": "tesseract",
        "ocrLanguages": "ron+eng",
        "inputKind": "both",
        "formats": ["txt", "docx", "pdf"],
        "docxLevel": 1,
        "spell": True,
        "joinHyphenatedLineBreaks": True,
        "excludeHF": True,
        "headerPct": 4,
        "footerPct": 4,
        "overwrite": True,
        "pdfMode": "searchable",
        "pdfTextPolicy": "ocr",
        "pdfOptimize": "standard",
        "preprocess": {
            "enabled": True,
            "autoRotate": True,
            "deskew": True,
            "denoise": True,
            "binarize": True,
            "skipBlankPages": False,
            "duplexRotate": "none",
            "splitOnBlankPages": False,
            "splitRanges": "",
            "dpi": 300,
        },
    },
    "PDF juridic": {
        "engine": "docling",
        "ocrLanguages": "ron+eng",
        "inputKind": "pdf",
        "formats": ["txt", "docx", "pdf"],
        "docxLevel": 2,
        "spell": True,
        "joinHyphenatedLineBreaks": True,
        "excludeHF": False,
        "headerPct": 4,
        "footerPct": 4,
        "overwrite": True,
        "pdfMode": "pdfa",
        "pdfTextPolicy": "skip_text",
        "pdfOptimize": "standard",
        "preprocess": {
            "enabled": True,
            "autoRotate": True,
            "deskew": True,
            "denoise": True,
            "binarize": True,
            "skipBlankPages": False,
            "duplexRotate": "none",
            "splitOnBlankPages": False,
            "splitRanges": "",
            "dpi": 300,
        },
    },
    "Scan slab (RapidOCR)": {
        "engine": "rapidocr",
        "ocrLanguages": "ron+eng",
        "inputKind": "both",
        "formats": ["txt", "pdf"],
        "docxLevel": 0,
        "spell": True,
        "joinHyphenatedLineBreaks": True,
        "excludeHF": False,
        "headerPct": 4,
        "footerPct": 4,
        "overwrite": True,
        "pdfMode": "searchable",
        "pdfTextPolicy": "force_ocr",
        "pdfOptimize": "strong",
        "preprocess": {
            "enabled": True,
            "autoRotate": True,
            "deskew": True,
            "denoise": True,
            "binarize": False,
            "skipBlankPages": True,
            "duplexRotate": "none",
            "splitOnBlankPages": False,
            "splitRanges": "",
            "dpi": 300,
        },
    },
    "TXT rapid (OS Native)": {
        "engine": "os_native",
        "ocrLanguages": "ron+eng",
        "inputKind": "both",
        "formats": ["txt"],
        "docxLevel": 0,
        "spell": True,
        "restoreDiacritics": True,
        "joinHyphenatedLineBreaks": True,
        "excludeHF": False,
        "headerPct": 4,
        "footerPct": 4,
        "overwrite": True,
        "pdfMode": "searchable",
        "pdfTextPolicy": "ocr",
        "pdfOptimize": "standard",
        "preprocess": {
            "enabled": True,
            "autoRotate": True,
            "deskew": True,
            "denoise": False,
            "binarize": False,
            "skipBlankPages": False,
            "duplexRotate": "none",
            "splitOnBlankPages": False,
            "splitRanges": "",
            "dpi": 300,
        },
    },
}

_ANONYMIZE_DEFAULTS = {
    "enabled": False,
    "name": True,
    "name_mode": "hybrid",
    "cnp": True,
    "address": True,
    "phone": True,
    "email": True,
    "id_series": True,
}


def _normalize_profile_settings(settings: dict) -> dict:
    normalized, _ = normalize_settings_for_v4(
        strip_sensitive_settings(settings),
    )
    raw_anonymize = normalized.get("anonymize")
    anonymize = dict(_ANONYMIZE_DEFAULTS)
    if isinstance(raw_anonymize, dict):
        anonymize.update(raw_anonymize)
    # Absența opțiunii în profilele vechi înseamnă explicit „dezactivat”, nu
    # „păstrează ce era bifat în interfață”.
    anonymize["enabled"] = bool(anonymize.get("enabled", False))
    normalized["anonymize"] = anonymize
    return normalized


def _read_custom_profiles() -> dict[str, dict]:
    if not PROFILE_PATH.exists():
        return {}
    try:
        data = json.loads(PROFILE_PATH.read_text(encoding="utf-8"))
    except Exception:
        return {}
    if not isinstance(data, dict):
        return {}
    profiles = {
        str(name): settings
        for name, settings in data.items()
        if isinstance(settings, dict)
    }
    safe_profiles = strip_sensitive_settings(profiles)
    if safe_profiles != profiles:
        # Curăță automat profilele create cu versiuni care persistau chei API.
        write_json_atomic(PROFILE_PATH, safe_profiles)
    return safe_profiles


def _write_custom_profiles(profiles: dict[str, dict]) -> None:
    write_json_atomic(PROFILE_PATH, strip_sensitive_settings(profiles))


def list_profiles() -> dict[str, dict]:
    profiles = {
        name: _normalize_profile_settings(settings)
        for name, settings in DEFAULT_PROFILES.items()
    }
    profiles.update(_read_custom_profiles())
    return {
        name: _normalize_profile_settings(settings)
        for name, settings in profiles.items()
    }


def save_profile(name: str, settings: dict) -> dict[str, dict]:
    clean_name = " ".join(str(name or "").split())
    if not clean_name:
        raise ValueError("Numele profilului este gol")
    if not isinstance(settings, dict):
        raise ValueError("Setările profilului sunt invalide")
    custom = _read_custom_profiles()
    custom[clean_name] = _normalize_profile_settings(settings)
    _write_custom_profiles(custom)
    return list_profiles()


def delete_profile(name: str) -> dict[str, dict]:
    custom = _read_custom_profiles()
    custom.pop(str(name or ""), None)
    _write_custom_profiles(custom)
    return list_profiles()
