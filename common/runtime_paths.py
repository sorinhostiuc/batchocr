"""Runtime storage paths for user-specific BatchOCR data."""
from __future__ import annotations

import json
import os
import sys
import tempfile
from pathlib import Path, PosixPath

APP_DATA_DIR_NAME = "BatchOCR"


def user_data_dir() -> Path:
    """Return the directory used for mutable user data.

    `BATCHOCR_DATA_DIR` is primarily for tests and portable/debug runs. Normal
    usage stores mutable state outside the source tree so a clean checkout stays
    clean after launching the app.
    """
    override = os.environ.get("BATCHOCR_DATA_DIR")
    if override:
        return Path(override).expanduser()

    app_dir_name = APP_DATA_DIR_NAME

    if os.name == "nt":
        base = os.environ.get("LOCALAPPDATA") or os.environ.get("APPDATA")
        if base:
            path_cls = Path if sys.platform == "win32" else PosixPath
            return path_cls(base) / app_dir_name

    if sys.platform == "darwin":
        return Path.home() / "Library" / "Application Support" / app_dir_name

    xdg_data = os.environ.get("XDG_DATA_HOME")
    if xdg_data:
        return Path(xdg_data) / app_dir_name
    return Path.home() / ".local" / "share" / app_dir_name


def runtime_path(relative_path: str | os.PathLike[str]) -> Path:
    path = Path(relative_path)
    if path.is_absolute():
        raise ValueError(f"Runtime path must be relative: {relative_path}")
    return user_data_dir() / path


def logs_dir() -> Path:
    """Directory for error/diagnostic logs.

    Lives under the app data dir (not the OS temp dir) so logs survive temp
    cleanup and users can actually find them.
    """
    return user_data_dir() / "logs"


def write_json_atomic(path: Path | str, data, *, sort_keys: bool = True) -> None:
    """Write JSON state via temp file + rename so readers never see partial files.

    A crash mid-write leaves the previous file intact instead of truncated JSON.
    """
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(
        prefix=path.name + ".", suffix=".tmp", dir=path.parent
    )
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(json.dumps(data, ensure_ascii=False, indent=2, sort_keys=sort_keys))
        os.replace(tmp_name, path)
    except Exception:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise
