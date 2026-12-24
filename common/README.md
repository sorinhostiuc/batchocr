# BatchOCR v4 — `common/`

Sursa comună pentru BatchOCR v4 pe Windows și macOS.

## Motoare OCR

- `os_native` — Apple Vision (macOS) / Windows WinRT OCR (Windows).
- `tesseract` — Tesseract 5 paralelizat pe pagini și fișiere.
- `rapidocr` — RapidOCR cu **PP-OCRv5 Latin** pe ONNX Runtime (modele descărcate în cache-ul writable al utilizatorului, niciodată în Program Files).
- `docling` — Docling cu selecție automată de backend OCR rapid (`ocrmac` pe macOS → `RapidOCR` → `Tesseract`).

## Date runtime

Toate fișierele mutable ale utilizatorului se rezolvă prin `common.runtime_paths`:
- Windows: `%LOCALAPPDATA%\BatchOCR`
- macOS: `~/Library/Application Support/BatchOCR`
- Suprascriere pentru teste/rulare portabilă: `BATCHOCR_DATA_DIR`
