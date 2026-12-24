"""Security helpers for settings that may be persisted or exported."""

from __future__ import annotations

import re
from copy import deepcopy


_SENSITIVE_KEY_NAMES = {
    "apikey",
    "accesstoken",
    "authtoken",
    "authorization",
    "bearertoken",
    "clientsecret",
    "password",
}


def _normalized_key(value) -> str:
    return re.sub(r"[^a-z0-9]", "", str(value or "").casefold())


def is_sensitive_setting_key(key) -> bool:
    return _normalized_key(key) in _SENSITIVE_KEY_NAMES


def strip_sensitive_settings(value):
    """Return a deep copy with credential-like mapping entries removed."""
    if isinstance(value, dict):
        return {
            key: strip_sensitive_settings(item)
            for key, item in value.items()
            if not is_sensitive_setting_key(key)
        }
    if isinstance(value, list):
        return [strip_sensitive_settings(item) for item in value]
    if isinstance(value, tuple):
        return tuple(strip_sensitive_settings(item) for item in value)
    return deepcopy(value)
