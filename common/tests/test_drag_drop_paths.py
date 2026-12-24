import os
import sys
from pathlib import Path


sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from common.main import _consume_pywebview_dnd_paths, _normalize_dropped_path


def _expected(path):
    return os.path.normpath(path)


def test_normalize_windows_file_url_from_pywebview_qt():
    expected = _expected(r"C:\Users\user\Desktop\scan 1.pdf")
    assert _normalize_dropped_path(("scan.pdf", "/C:/Users/user/Desktop/scan%201.pdf")) == expected


def test_normalize_file_url_keeps_absolute_windows_path():
    expected = _expected(r"Y:\Scanuri\scan 1.pdf")
    assert _normalize_dropped_path("file:///Y:/Scanuri/scan%201.pdf") == expected


def test_consume_pywebview_dnd_paths_clears_and_dedupes():
    state = {
        "paths": [
            ("a.pdf", "/C:/x/a.pdf"),
            ("a.pdf", "/C:/x/a.pdf"),
            ("b.pdf", "/C:/x/b.pdf"),
        ]
    }

    assert _consume_pywebview_dnd_paths(state) == [
        _expected(r"C:\x\a.pdf"),
        _expected(r"C:\x\b.pdf"),
    ]
    assert state["paths"] == []
