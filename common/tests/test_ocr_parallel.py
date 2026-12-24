"""Teste pentru paralelizarea OCR pe pagini (_ocr_pages_parallel)."""
import sys
import threading
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from common import ocr_engines
from common.ocr_engines import _ocr_pages_parallel, ocr_cpu_budget


def _images(n):
    # Imaginile reale sunt PIL.Image; helperul nu le inspectează, doar le pasează
    # worker-ului. Folosim întregi simpli ca surogat.
    return list(range(1, n + 1))


def test_results_in_page_order_regardless_of_completion():
    # Worker care termină în ordine inversă: pagina 1 cel mai lent.
    def worker(page_idx, img):
        time.sleep((10 - page_idx) * 0.005)
        return f"page-{page_idx}-img-{img}"

    out = _ocr_pages_parallel(_images(8), worker, total=8)
    assert out == [f"page-{i}-img-{i}" for i in range(1, 9)]


def test_serial_and_parallel_produce_identical_output():
    def worker(page_idx, img):
        return (page_idx, img * 2)

    imgs = _images(12)
    serial = [worker(i, v) for i, v in enumerate(imgs, start=1)]
    parallel = _ocr_pages_parallel(imgs, worker, total=12)
    assert parallel == serial


def test_progress_reports_monotonically_to_total():
    seen = []
    lock = threading.Lock()

    def worker(page_idx, img):
        return page_idx

    def progress(done, total, label):
        with lock:
            seen.append((done, total))

    _ocr_pages_parallel(_images(10), worker, total=10, progress=progress)
    dones = [d for d, _ in seen]
    assert dones == sorted(dones)
    assert max(dones) == 10
    assert all(t == 10 for _, t in seen)


def test_single_page_uses_serial_path():
    calls = []

    def worker(page_idx, img):
        calls.append(threading.get_ident())
        return page_idx

    out = _ocr_pages_parallel(_images(1), worker, total=1)
    assert out == [1]
    # Calea serială rulează pe thread-ul apelant.
    assert calls == [threading.get_ident()]


def test_concurrency_never_exceeds_budget():
    budget = ocr_cpu_budget()
    active = {"now": 0, "max": 0}
    lock = threading.Lock()

    def worker(page_idx, img):
        with lock:
            active["now"] += 1
            active["max"] = max(active["max"], active["now"])
        time.sleep(0.01)
        with lock:
            active["now"] -= 1
        return page_idx

    _ocr_pages_parallel(_images(budget * 4), worker, total=budget * 4)
    assert active["max"] <= budget


def test_worker_exception_propagates():
    def worker(page_idx, img):
        if page_idx == 3:
            raise ValueError("boom")
        return page_idx

    try:
        _ocr_pages_parallel(_images(8), worker, total=8)
    except ValueError as e:
        assert "boom" in str(e)
    else:
        raise AssertionError("excepția din worker trebuia propagată")

    # Semaforul nu trebuie să rămână cu permise pierdute după eroare.
    sem = ocr_engines._OCR_CPU_SEMAPHORE
    acquired = 0
    try:
        while sem.acquire(blocking=False):
            acquired += 1
    finally:
        for _ in range(acquired):
            sem.release()
    assert acquired == ocr_engines._OCR_CPU_BUDGET


def test_budget_env_override(monkeypatch):
    monkeypatch.setenv("BATCHOCR_OCR_THREADS", "3")
    assert ocr_cpu_budget() == 3
    monkeypatch.setenv("BATCHOCR_OCR_THREADS", "garbage")
    assert ocr_cpu_budget() >= 1
