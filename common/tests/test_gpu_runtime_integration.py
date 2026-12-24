"""Opt-in release verification using real Torch, OCR, and cached NER models.

Run this file as a frozen diagnostic entry point (using the release PYZ), or
from source with ``python -m common.tests.test_gpu_runtime_integration``.
``--report FILE --work-dir DIR --expect-torch-build cpu --force-cpu`` verifies
the CPU release. ``--expect-torch-build cuda --expect-overlay DIR`` additionally
requires both packages and their metadata to load from the activated overlay.

The pytest cases run only when BATCHOCR_TEST_CPU_EXE or BATCHOCR_TEST_CUDA_EXE
names an already-built diagnostic executable. They never install packages or
download models. BATCHOCR_TEST_CUDA_RUNTIME selects an already-verified overlay.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys
import time
import traceback


def _inside(path: str | Path, root: str | Path) -> bool:
    return Path(path).resolve().is_relative_to(Path(root).resolve())


def _torch_evidence(expected_build: str, expected_overlay: str | None) -> dict:
    from importlib import metadata
    import torch
    import torchvision

    packages = {}
    for name, module in (("torch", torch), ("torchvision", torchvision)):
        distribution = metadata.distribution(name)
        metadata_root = str(distribution.locate_file(""))
        packages[name] = {
            "version": str(module.__version__),
            "file": str(module.__file__),
            "metadata_version": distribution.version,
            "metadata_root": metadata_root,
        }
        assert str(module.__version__) == distribution.version, packages[name]
        if expected_overlay:
            assert _inside(module.__file__, expected_overlay), packages[name]
            assert _inside(metadata_root, expected_overlay), packages[name]
        elif getattr(sys, "frozen", False):
            assert _inside(module.__file__, sys._MEIPASS), packages[name]
            assert _inside(metadata_root, sys._MEIPASS), packages[name]

    cuda_available = torch.cuda.is_available()
    evidence = {
        "packages": packages,
        "compiled_cuda": torch.version.cuda,
        "cuda_available": cuda_available,
        "selected_overlay": os.environ.get("BATCHOCR_SELECTED_GPU_RUNTIME"),
        "force_cpu": os.environ.get("BATCHOCR_FORCE_CPU"),
    }
    from common.gpu_runtime import runtime_status
    evidence["bootstrap_status"] = runtime_status()
    if expected_build == "cpu":
        assert torch.version.cuda is None, evidence
        assert not cuda_available, evidence
    elif expected_build == "cuda":
        assert torch.version.cuda is not None, evidence
    if expected_overlay:
        assert cuda_available, evidence

    evidence["operations"] = []
    for device in (["cpu", "cuda"] if cuda_available else ["cpu"]):
        value = torch.tensor([1.0, 2.0, 3.0], device=device).square().sum()
        boxes = torch.tensor([[0, 0, 10, 10], [0, 0, 10, 10], [20, 20, 30, 30]], dtype=torch.float32, device=device)
        scores = torch.tensor([0.9, 0.8, 0.7], device=device)
        kept = torchvision.ops.nms(boxes, scores, 0.5).cpu().tolist()
        if device == "cuda":
            torch.cuda.synchronize()
            evidence["device_name"] = torch.cuda.get_device_name()
        assert value.item() == 14.0 and kept == [0, 2], (device, value.item(), kept)
        evidence["operations"].append({"device": device, "tensor_sum": value.item(), "nms": kept})
    return evidence


def _worker_process(expected_build: str, expected_overlay: str | None, report: str) -> None:
    try:
        # A frozen worker executes main/bootstrap before freeze_support hands
        # control to multiprocessing. Source spawn imports this module instead.
        if not getattr(sys, "frozen", False):
            from common.gpu_runtime import bootstrap
            bootstrap()
        result = {"ok": True, "result": _torch_evidence(expected_build, expected_overlay)}
    except Exception:
        result = {"ok": False, "traceback": traceback.format_exc()}
    Path(report).write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    if not result["ok"]:
        raise SystemExit(1)


def _worker_evidence(expected_build: str, expected_overlay: str | None, work_dir: Path) -> dict:
    import multiprocessing

    report = work_dir / "spawned-worker.json"
    process = multiprocessing.get_context("spawn").Process(
        target=_worker_process, args=(expected_build, expected_overlay, str(report)),
    )
    process.start()
    process.join(timeout=150)
    if process.is_alive():
        # This is solely the diagnostic worker we just created.
        process.terminate()
        process.join(timeout=10)
        raise AssertionError("Spawned diagnostic worker exceeded 150 seconds")
    assert report.is_file(), f"Worker exited {process.exitcode} without a report"
    result = json.loads(report.read_text(encoding="utf-8"))
    assert process.exitcode == 0 and result["ok"], result
    return result["result"]


def _ocr_fixture(work_dir: Path) -> Path:
    from PIL import Image, ImageDraw, ImageFont

    image = Image.new("RGB", (1000, 700), "white")
    draw = ImageDraw.Draw(image)
    font = ImageFont.truetype(str(Path(os.environ.get("WINDIR", "C:/Windows")) / "Fonts/arial.ttf"), 40)
    for y, label in ((35, "HEADER TOKEN"), (300, "BODY TOKEN"), (560, "FIGURE TOKEN")):
        draw.text((80, y), label, font=font, fill="black")
    fixture = work_dir / "runtime-options.tiff"
    Image.new("RGB", image.size, "white").save(fixture, save_all=True, append_images=[image])
    fixture.with_suffix(".tiff.prepregions.json").write_text(json.dumps({
        "regions": {"3": [{"type": "figure", "action": "skip", "source": "manual",
                             "x": 0, "y": 70, "w": 100, "h": 30}]}
    }), encoding="utf-8")
    return fixture


def _ocr_evidence(name: str, fixture: Path, expected_device: str | None = None) -> dict:
    from common import ocr_engines

    engine = ocr_engines.get_engine(
        name, languages="eng", use_preprocessing=False, skip_blank_pages=True,
        dpi=150, exclude_header_footer=True, header_ratio=0.2, footer_ratio=0,
        header_first_only=True, ocr_backend="rapidocr",
    )
    result = engine.process_pdf_paged(str(fixture), page_map=[2, 3])
    evidence = {
        "engine": name, "text": result.text,
        "pages": [{"original": page.original_page, "skipped_blank": page.skipped_blank,
                   "paragraphs": len(page.paragraphs)} for page in result.pages],
    }
    assert len(result.pages) == 2, evidence
    assert [page.original_page for page in result.pages] == [2, 3], evidence
    assert result.pages[0].skipped_blank and not result.pages[1].skipped_blank, evidence
    assert "HEADER TOKEN" in result.text and "BODY TOKEN" in result.text, evidence
    assert "FIGURE" not in result.text, evidence
    if name == "docling":
        evidence["layout_model_devices"] = [
            next(pipeline.layout_model.layout_predictor._model.parameters()).device.type
            for pipeline in engine._converter.initialized_pipelines.values()
        ]
        assert evidence["layout_model_devices"], evidence
        if expected_device:
            assert set(evidence["layout_model_devices"]) == {expected_device}, evidence
    return evidence


def _ner_evidence(expected_device: str | None) -> dict:
    from common import anonymizer

    nlp = anonymizer._load_ner_pipeline()
    if nlp is None:
        # Surface the underlying dependency/cache failure instead of treating
        # the product's deliberate rules-only fallback as a successful NER run.
        from transformers import AutoModelForTokenClassification, AutoTokenizer, pipeline
        model_id = os.environ.get("BATCHOCR_ANON_NER_MODEL", anonymizer._NER_MODEL_ID)
        tokenizer = AutoTokenizer.from_pretrained(model_id, local_files_only=True)
        model = AutoModelForTokenClassification.from_pretrained(model_id, local_files_only=True)
        anonymizer._configure_ner_model(model, tokenizer, model_id)
        pipeline("token-classification", model=model, tokenizer=tokenizer, aggregation_strategy="simple")
        raise AssertionError("Product NER initialization failed despite direct initialization succeeding")
    device = next(nlp.model.parameters()).device.type
    if expected_device:
        assert device == expected_device, (device, expected_device)
    short = "Pacientul Xavier Dumont a fost consultat în această clinică."
    evidence = {"device": device, "pipeline_device": str(nlp.device), "cases": []}
    for name, text in (("short", short), ("long", "Acest text descrie o consultație medicală obișnuită. " * 100 + short)):
        spans = anonymizer._ner_person_spans(text)
        found = [text[start:end] for start, end in spans]
        redacted = anonymizer.anonymize_text(text, {"enabled": True, "name": True, "name_mode": "hybrid"})
        assert any("Xavier Dumont" in person for person in found), found
        assert "Xavier Dumont" not in redacted and "[NUME]" in redacted, redacted
        evidence["cases"].append({"case": name, "characters": len(text), "detected": found, "redacted": True})
    return evidence


def main() -> int:
    import argparse
    import multiprocessing

    # The helper's child/install CLI must work before the diagnostic parser,
    # exactly as in the actual launcher, and before any ML dependency imports.
    if "--force-cpu" in sys.argv:
        os.environ["BATCHOCR_FORCE_CPU"] = "1"
    from common import gpu_runtime
    handled = gpu_runtime.bootstrap()
    if handled is not None:
        return handled
    multiprocessing.freeze_support()
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--report", type=Path, required=True)
    parser.add_argument("--work-dir", type=Path, required=True)
    parser.add_argument("--expect-torch-build", choices=("cpu", "cuda", "any"), default="any")
    parser.add_argument("--expect-overlay")
    parser.add_argument("--force-cpu", action="store_true")
    parser.add_argument("--runtime-only", action="store_true")
    args = parser.parse_args()
    args.report.parent.mkdir(parents=True, exist_ok=True)
    args.work_dir.mkdir(parents=True, exist_ok=True)
    os.environ["HF_HUB_OFFLINE"] = "1"
    os.environ["TRANSFORMERS_OFFLINE"] = "1"
    os.environ["BATCHOCR_ANON_NER_ALLOW_DOWNLOAD"] = "0"
    payload = {"ok": False, "frozen": bool(getattr(sys, "frozen", False)),
               "executable": sys.executable, "meipass": str(getattr(sys, "_MEIPASS", "")),
               "python": sys.version, "cases": []}
    started = time.monotonic()

    def save() -> None:
        payload["elapsed_seconds"] = round(time.monotonic() - started, 2)
        args.report.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")

    def case(name, operation) -> bool:
        before = time.monotonic()
        try:
            result = operation()
            row = {"name": name, "ok": True, "result": result}
        except Exception:
            row = {"name": name, "ok": False, "traceback": traceback.format_exc()}
        row["seconds"] = round(time.monotonic() - before, 2)
        payload["cases"].append(row)
        save()
        if sys.stdout is not None:
            print(f"{name}: {'PASS' if row['ok'] else 'FAIL'} ({row['seconds']}s)", flush=True)
        return row["ok"]

    runtime_ok = case("runtime", lambda: _torch_evidence(args.expect_torch_build, args.expect_overlay))
    if runtime_ok and not args.runtime_only:
        case("spawned_worker", lambda: _worker_evidence(args.expect_torch_build, args.expect_overlay, args.work_dir))
        def initialize_product():
            import common.main
            return {"file": common.main.__file__, "sys_path": sys.path,
                    "cache_env": {key: os.environ.get(key) for key in (
                        "HF_HOME", "HUGGINGFACE_HUB_CACHE", "BATCHOCR_ANON_NER_MODEL")}}
        if case("product_import", initialize_product):
            fixture = _ocr_fixture(args.work_dir)
            expected_device = "cuda" if args.expect_overlay else ("cpu" if args.expect_torch_build == "cpu" else None)
            for name in ("tesseract", "os_native", "rapidocr", "docling"):
                case(name, lambda name=name: _ocr_evidence(name, fixture, expected_device))
            case("ner", lambda: _ner_evidence(expected_device))
    payload["ok"] = bool(payload["cases"]) and all(row["ok"] for row in payload["cases"])
    save()
    return 0 if payload["ok"] else 1


def _artifact_probe(tmp_path, executable, *arguments, overlay=None, env_updates=None):
    report = tmp_path / "runtime-integration.json"
    env = os.environ.copy()
    env.pop("BATCHOCR_SELECTED_GPU_RUNTIME", None)
    env.pop("BATCHOCR_FORCE_CPU", None)
    if overlay:
        env["BATCHOCR_SELECTED_GPU_RUNTIME"] = str(overlay)
        env["BATCHOCR_GPU_ROOT"] = os.environ.get("BATCHOCR_TEST_GPU_ROOT", str(Path(overlay).parent))
    env.update(env_updates or {})
    command = [str(executable), "--report", str(report), "--work-dir", str(tmp_path), *arguments]
    process = subprocess.run(command, env=env, capture_output=True, text=True, timeout=600,
                             creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    assert report.is_file(), (process.returncode, process.stdout, process.stderr)
    result = json.loads(report.read_text(encoding="utf-8"))
    assert process.returncode == 0 and result["ok"], result
    assert result["frozen"], result
    return result


def test_frozen_cpu_release_runs_four_engines_and_ner(tmp_path):
    import pytest
    executable = os.environ.get("BATCHOCR_TEST_CPU_EXE")
    if not executable:
        pytest.skip("Set BATCHOCR_TEST_CPU_EXE to the frozen diagnostic executable")
    result = _artifact_probe(tmp_path, executable, "--expect-torch-build", "cpu", "--force-cpu")
    assert {row["name"] for row in result["cases"]} == {
        "runtime", "spawned_worker", "product_import", "tesseract", "os_native", "rapidocr", "docling", "ner"}


def test_frozen_cuda_overlay_runs_four_engines_and_ner(tmp_path):
    import pytest
    executable = os.environ.get("BATCHOCR_TEST_CUDA_EXE")
    overlay = os.environ.get("BATCHOCR_TEST_CUDA_RUNTIME")
    if not executable or not overlay:
        pytest.skip("Set BATCHOCR_TEST_CUDA_EXE and BATCHOCR_TEST_CUDA_RUNTIME")
    _artifact_probe(tmp_path, executable, "--expect-torch-build", "cuda", "--expect-overlay", overlay, overlay=overlay)


def test_force_cpu_overrides_inherited_cuda_runtime(tmp_path):
    import pytest
    executable = os.environ.get("BATCHOCR_TEST_CPU_EXE")
    overlay = os.environ.get("BATCHOCR_TEST_CUDA_RUNTIME")
    if not executable or not overlay:
        pytest.skip("Set BATCHOCR_TEST_CPU_EXE and BATCHOCR_TEST_CUDA_RUNTIME")
    result = _artifact_probe(tmp_path, executable, "--expect-torch-build", "cpu", "--force-cpu", "--runtime-only", overlay=overlay)
    assert result["cases"][0]["result"]["compiled_cuda"] is None


def test_frozen_corrupt_runtime_marker_keeps_cpu_available(tmp_path):
    import pytest
    executable = os.environ.get("BATCHOCR_TEST_CPU_EXE")
    if not executable:
        pytest.skip("Set BATCHOCR_TEST_CPU_EXE to the frozen diagnostic executable")
    runtime_root = tmp_path / "broken-runtime"
    runtime_root.mkdir()
    (runtime_root / "active.json").write_text("{broken", encoding="utf-8")
    result = _artifact_probe(tmp_path, executable, "--expect-torch-build", "cpu", "--runtime-only",
                             env_updates={"BATCHOCR_GPU_ROOT": str(runtime_root)})
    runtime = result["cases"][0]["result"]
    assert runtime["bootstrap_status"]["mode"] == "cpu"
    assert runtime["selected_overlay"] is None


def test_frozen_cuda_unavailable_falls_back_to_cpu(tmp_path):
    import pytest
    executable = os.environ.get("BATCHOCR_TEST_CPU_EXE")
    overlay = os.environ.get("BATCHOCR_TEST_CUDA_RUNTIME")
    if not executable or not overlay:
        pytest.skip("Set BATCHOCR_TEST_CPU_EXE and BATCHOCR_TEST_CUDA_RUNTIME")
    result = _artifact_probe(tmp_path, executable, "--expect-torch-build", "cpu", "--runtime-only",
                             overlay=overlay, env_updates={"CUDA_VISIBLE_DEVICES": ""})
    runtime = result["cases"][0]["result"]
    assert runtime["bootstrap_status"]["mode"] == "cpu"
    assert runtime["selected_overlay"] is None
    assert runtime["bootstrap_status"]["reason"], runtime


if __name__ == "__main__":
    if not getattr(sys, "frozen", False):
        sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
    raise SystemExit(main())
