"""
BatchOCR v4 — common entry point
pywebview + Vite frontend

Modul dublu de rulare:
  • fără argumente → deschide UI
  • --download-models {rapidocr|docling|anon-ner|all} → pre-descarcă modelele în
    cache-ul utilizatorului (fără GUI).
  • --list-engines → afișează starea celor 4 motoare rapide (JSON).
"""

import os
import sys
import ntpath
from pathlib import Path

# CPython's optional WMI probe can block Windows startup before pywebview opens
# a window. Use platform's existing Win32 fallbacks within this process only.
# https://github.com/python/cpython/issues/112278
if sys.platform == "win32":
    import platform as _platform
    if hasattr(_platform, "_wmi"):
        _platform._wmi = None

# Repo-ul e partajat Mac↔Windows printr-un drive de rețea; .pyc-urile compilate
# pe o platformă strică traceback-urile pe cealaltă (căi Y:\ inexistente).
# În development nu scriem bytecode în repo. Build-urile PyInstaller nu sunt
# afectate (rulează frozen).
if not getattr(sys, "frozen", False):
    sys.dont_write_bytecode = True

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
    __package__ = "common"

# Keep the platform's multiprocessing default (spawn on macOS). Forking after
# Cocoa or Torch has started threads is unsafe. The platform launchers call
# freeze_support() before importing this module so frozen workers do not reopen UI.

import json
try:
    import webview
except ImportError:
    webview = None
from urllib.parse import unquote, urlparse

from .api import Api
from .ocr_engines import (
    ENGINE_LABELS,
    ENGINE_ORDER,
    canonical_engine_id,
    download_rapidocr_models,
    list_engines,
    os_native_info,
    rapidocr_runtime_info,
    require_engine_allowed,
    resolve_docling_ocr_backend,
)
from .runtime_paths import user_data_dir


MAIN_WINDOW_WIDTH = 1800
MAIN_WINDOW_HEIGHT = 900
MAIN_WINDOW_MIN_SIZE = (1500, 760)


def _looks_like_windows_drive_path(raw: str) -> bool:
    start = 1 if raw.startswith(("/", "\\")) else 0
    return (
        len(raw) >= start + 3
        and raw[start].isalpha()
        and raw[start + 1] == ":"
        and raw[start + 2] in {"/", "\\"}
    )


def print_engine_statuses() -> int:
    from .gpu_runtime import runtime_status
    payload = {
        "app": "BatchOCR v4",
        "runtime": runtime_status(),
        "engines": list_engines(),
        "os_native": os_native_info(),
        "rapidocr": rapidocr_runtime_info(),
        "docling_ocr_backend": resolve_docling_ocr_backend(),
        "cache_env": {
            name: os.environ.get(name, "")
            for name in (
                "BATCHOCR_CACHE_DIR",
                "HF_HOME",
                "HUGGINGFACE_HUB_CACHE",
                "TRANSFORMERS_CACHE",
                "DOCLING_CACHE_DIR",
                "XDG_CACHE_HOME",
            )
        },
    }
    print(json.dumps(payload, indent=2, ensure_ascii=False))
    return 0


def download_models(target: str) -> int:
    """Descarcă modelele OCR ușoare (RapidOCR / Docling / anon-ner). Returnează exit code."""
    requested = str(target or "all").strip().lower()
    target_aliases = {
        "rapid-ocr": "rapidocr",
        "ppocrv5": "rapidocr",
        "anon_ner": "anon-ner",
        "romanian-ner": "anon-ner",
    }
    requested = target_aliases.get(requested, canonical_engine_id(requested))
    if requested == "all":
        targets = {"rapidocr", "docling"}
    elif requested == "anon-ner":
        targets = {"anon-ner"}
    elif requested in ENGINE_LABELS:
        try:
            targets = {require_engine_allowed(requested)}
        except ValueError as exc:
            print(f"!! {exc}")
            return 2
    else:
        print(f"!! Țintă de model necunoscută: {target}")
        return 2

    exit_code = 0
    explicit = requested != "all"

    if "rapidocr" in targets:
        try:
            print(">> Descarcă modelele RapidOCR (PP-OCRv5 Latin, ~25 MB)...")
            info = download_rapidocr_models()
            print(f">> RapidOCR ({info.get('ocr_version') or 'ONNX'} / {info.get('backend')}): OK")
        except Exception as e:
            exit_code = 1
            if not explicit:
                print(f"!! RapidOCR indisponibil — sari ({e})")
            else:
                print(f"!! RapidOCR failed: {e}")
                exit_code = 1

    if "docling" in targets:
        try:
            print(">> Descarcă modelele Docling (layout & tabele)...")
            import inspect
            from docling.utils.model_downloader import download_models as fetch_docling_models
            # Constructor-only initialization does not prefetch artifacts.
            # Disable optional VLM/enrichment downloads across Docling 2.x.
            options = {
                name: name in {"with_layout", "with_tableformer"}
                for name in inspect.signature(fetch_docling_models).parameters
                if name.startswith("with_")
            }
            fetch_docling_models(**options)
            print(">> Docling: OK")
        except ImportError:
            print("!! Docling nu e inclus în acest build — sari.")
            exit_code = 1
        except Exception as e:
            print(f"!! Docling failed: {e}")
            exit_code = 1

    if "anon-ner" in targets:
        try:
            print(">> Descarcă modelul NER românesc pentru anonimizare nume...")
            from transformers import AutoModelForTokenClassification, AutoTokenizer
            model_id = "dumitrescustefan/bert-base-romanian-ner"
            AutoTokenizer.from_pretrained(model_id)
            AutoModelForTokenClassification.from_pretrained(model_id)
            print(">> Anonimizare NER românesc: OK")
        except ImportError:
            if not explicit:
                print("!! transformers nu este inclus în acest build — sari.")
            else:
                print("!! transformers nu este instalat; modelul NER nu poate fi descărcat.")
                exit_code = 1
        except Exception as e:
            if not explicit:
                print(f"!! modelul NER pentru anonimizare nu a fost descărcat — sari ({e})")
            else:
                print(f"!! anon-ner failed: {e}")
                exit_code = 1

    return exit_code


def get_frontend_path():
    """Calea către frontend (dev sau built)."""
    if getattr(sys, "frozen", False):
        # PyInstaller bundle
        return os.path.join(sys._MEIPASS, "dist_frontend")

    # Development: prefer source frontend so `python main.py` verifies current
    # common/frontend edits without requiring a Vite build.
    base = os.path.dirname(os.path.abspath(__file__))
    src = os.path.join(base, "frontend")
    if os.path.isdir(src):
        return src

    built = os.path.join(base, "dist_frontend")
    if os.path.isdir(built):
        return built

    # Fallback: Vite dev server
    return None


def get_preview_url():
    """File URL for preview.html (sibling of index.html in dist_frontend)."""
    if getattr(sys, "frozen", False):
        base = os.path.join(sys._MEIPASS, "dist_frontend")
    else:
        here = os.path.dirname(os.path.abspath(__file__))
        src = os.path.join(here, "frontend")
        if os.path.isdir(src):
            base = src
        elif os.path.isdir(os.path.join(here, "dist_frontend")):
            base = os.path.join(here, "dist_frontend")
        else:
            return "http://localhost:5173/preview.html"  # Vite dev
    # Returnăm cale locală (nu file:// URI) ca pywebview să servească
    # preview.html prin serverul HTTP intern — altfel WebView2 blochează
    # `<script type="module" src="./src/preview-entry.js">` prin CORS.
    return os.path.join(base, "preview.html")


def _normalize_dropped_path(value) -> str:
    raw = ""
    if isinstance(value, (list, tuple)) and len(value) >= 2:
        raw = str(value[1] or "")
    elif isinstance(value, dict):
        raw = str(value.get("pywebviewFullPath") or value.get("path") or value.get("url") or "")
    else:
        raw = str(value or "")

    if raw.startswith("file://"):
        parsed = urlparse(raw)
        raw = f"//{parsed.netloc}{parsed.path}" if parsed.netloc else parsed.path
    raw = unquote(raw)
    if _looks_like_windows_drive_path(raw):
        if raw[0] in {"/", "\\"}:
            raw = raw[1:]
        return ntpath.normpath(raw.replace("/", "\\"))
    if os.name == "nt":
        raw = raw.replace("/", "\\")
        if len(raw) >= 4 and raw[0] == "\\" and raw[2] == ":":
            raw = raw[1:]
    else:
        raw = raw.replace("/", os.sep)
    return os.path.normpath(raw) if raw else ""


def _consume_pywebview_dnd_paths(dnd_state) -> list[str]:
    raw_paths = list((dnd_state or {}).get("paths") or [])
    if dnd_state is not None:
        dnd_state["paths"] = []
    paths = []
    seen = set()
    for raw in raw_paths:
        path = _normalize_dropped_path(raw)
        key = os.path.normcase(path)
        if path and key not in seen:
            seen.add(key)
            paths.append(path)
    return paths


def _wire_native_drag_drop(window):
    """pywebview 5 atașează calea completă la fișierele droppate DOAR Python-side
    (`e['dataTransfer']['files'][i]['pywebviewFullPath']`). WebView2 nu expune
    `file.path` în JS DOM File API. Soluția: handler Python care extrage
    path-urile și le împinge în JS prin `evaluate_js` → frontend-ul le adaugă
    ca surse normal.
    """
    try:
        from webview.dom import DOMEventHandler, _dnd_state
    except ImportError:
        print("[drop] pywebview.dom indisponibil (versiune < 5) — drop dezactivat")
        return

    def on_drop(e):
        try:
            paths = _consume_pywebview_dnd_paths(_dnd_state)
            if not paths:
                files = e.get("dataTransfer", {}).get("files", []) or []
                paths = [_normalize_dropped_path(f) for f in files]
                paths = [p for p in paths if p]
            if not paths:
                print("[drop] nu am primit căi locale pentru fișierele trase")
                return
            js = f"window.__onNativeDrop && window.__onNativeDrop({json.dumps(paths)})"
            window.evaluate_js(js)
            print(f"[drop] adăugate prin drag/drop: {len(paths)}")
        except Exception as ex:
            print(f"[drop] handler failed: {ex}")

    def on_dragover(_e):
        # Necesar: fără preventDefault pe dragover, drop nu se declanșează.
        return

    try:
        window.dom.document.events.drop += DOMEventHandler(on_drop, True, True)
        window.dom.document.events.dragover += DOMEventHandler(on_dragover, True, True)
    except Exception as ex:
        print(f"[drop] nu pot atașa DOM events: {ex}")


def main():
    if webview is None:
        raise RuntimeError("Interfața necesită pywebview. Instalează requirements.txt pentru platforma curentă.")
    api = Api()
    frontend = get_frontend_path()
    window_title = "BatchOCR v4 — OCR Rapid"

    if frontend:
        # Serve static files
        url = os.path.join(frontend, "index.html")
        window = webview.create_window(
            window_title,
            url=url,
            js_api=api,
            width=MAIN_WINDOW_WIDTH,
            height=MAIN_WINDOW_HEIGHT,
            min_size=MAIN_WINDOW_MIN_SIZE,
        )
    else:
        # Dev mode: Vite dev server
        window = webview.create_window(
            window_title,
            url="http://localhost:5173",
            js_api=api,
            width=MAIN_WINDOW_WIDTH,
            height=MAIN_WINDOW_HEIGHT,
            min_size=MAIN_WINDOW_MIN_SIZE,
        )

    # Înregistrează main window în Api ca să folosim ferestra corectă pentru
    # file dialogs (NU webview.windows[0], care e neclar după ce mai creăm
    # fereastra de preview).
    api.set_main_window(window)

    # Activează drag-and-drop nativ — wiring după ce DOM-ul e gata
    window.events.loaded += lambda: _wire_native_drag_drop(window)

    # Preview-ul se creează la cerere. Pe Windows/WebView2, fereastra hidden
    # pre-creată poate încărca preview.html fără payload și apoi să nu se mai
    # reîncarce corect la primul click.
    preview_url = get_preview_url()
    api.set_preview_window(None, preview_url)

    # Flag global de quit. Main window close → True → preview close handler
    # știe să lase închiderea reală în loc să ascundă fereastra.
    quit_state = {"quitting": False}
    api.set_quit_state(quit_state)

    def _on_main_closing():
        # User clicked red × pe main → închidem TOTUL.
        quit_state["quitting"] = True
        # 1. Anulează OCR-ul în curs (dacă există) — thread-urile worker sunt
        #    daemon și mor cu procesul, dar cancel-ul oprește I/O activ rapid.
        try:
            if api._processor is not None:
                api._processor.cancel()
        except Exception:
            pass
        try:
            api._hot_stop.set()
        except Exception:
            pass
        # 2. Distruge fereastra de preview dacă a fost creată.
        try:
            if api._preview_window is not None:
                api._preview_window.destroy()
        except Exception:
            pass
        # 3. FAILSAFE pe macOS: pywebview uneori menține NSApplication viu
        #    după ce toate window-urile sunt destroy-uite.
        if sys.platform == "darwin":
            import threading
            import time

            def _force_quit():
                time.sleep(1.5)
                os._exit(0)

            threading.Thread(target=_force_quit, daemon=True).start()
        return True  # allow main close

    window.events.closing += _on_main_closing

    # Implicit pywebview pornește în private mode și șterge localStorage la
    # fiecare rulare — setările UI nu supraviețuiau repornirii. Persistăm
    # storage-ul webview în folderul de date al aplicației.
    storage_dir = user_data_dir() / "webview_storage"
    try:
        storage_dir.mkdir(parents=True, exist_ok=True)
    except OSError:
        pass
    webview.start(
        debug=os.environ.get("BATCHOCR_DEBUG") == "1",
        private_mode=False,
        storage_path=str(storage_dir),
    )

    os._exit(0)


def run_cli() -> int:
    if len(sys.argv) >= 2 and sys.argv[1] == "--download-models":
        target = (sys.argv[2] if len(sys.argv) >= 3 else "all").lower()
        return download_models(target)
    if len(sys.argv) >= 2 and sys.argv[1] == "--list-engines":
        return print_engine_statuses()
    main()
    return 0


if __name__ == "__main__":
    sys.exit(run_cli())
