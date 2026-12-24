import json
from concurrent.futures import ThreadPoolExecutor

import common.api as api_module
from common.api import Api
from common.batch_processor import _load_manual_anon_boxes


def test_manual_sidecars_round_trip_multiple_pages(tmp_path):
    source = tmp_path / "scan.pdf"
    api = Api()
    boxes = [{"x": 10, "y": 20, "w": 30, "h": 8, "label": "ION POPESCU"}]
    regions = [{"type": "table", "x": 5, "y": 6, "w": 70, "h": 20, "source": "manual"}]

    assert api.save_anon_boxes(str(source), 1, boxes)["ok"] is True
    assert api.save_preprocess_regions(str(source), 2, regions)["ok"] is True

    assert api.load_anon_boxes(str(source), 1) == {"ok": True, "boxes": boxes}
    assert api.load_preprocess_regions(str(source), 2) == {"ok": True, "regions": regions}


def test_concurrent_page_updates_do_not_overwrite_each_other(tmp_path):
    source = tmp_path / "concurrent.pdf"
    api = Api()

    def save(page):
        return api.save_anon_boxes(
            str(source), page,
            [{"x": page, "y": page, "w": 10, "h": 5, "label": f"P{page}"}],
        )

    with ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(save, range(1, 21)))

    assert all(result["ok"] for result in results)
    stored = json.loads((tmp_path / "concurrent.pdf.anonboxes.json").read_text(encoding="utf-8"))
    assert sorted(int(page) for page in stored["anon_boxes"]) == list(range(1, 21))


def test_failed_atomic_write_preserves_previous_sidecar(tmp_path, monkeypatch):
    source = tmp_path / "atomic.pdf"
    api = Api()
    assert api.save_anon_boxes(str(source), 1, [{"label": "vechi"}])["ok"] is True
    sidecar = tmp_path / "atomic.pdf.anonboxes.json"
    before = sidecar.read_text(encoding="utf-8")

    def fail_write(*args, **kwargs):
        raise OSError("disk full")

    monkeypatch.setattr(api_module, "write_json_atomic", fail_write)
    result = api.save_anon_boxes(str(source), 2, [{"label": "nou"}])

    assert result["ok"] is False
    assert "disk full" in result["error"]
    assert sidecar.read_text(encoding="utf-8") == before


def test_corrupt_sidecar_is_reported_and_not_silently_replaced(tmp_path):
    source = tmp_path / "broken.pdf"
    sidecar = tmp_path / "broken.pdf.anonboxes.json"
    sidecar.write_text("{broken", encoding="utf-8")
    api = Api()

    loaded = api.load_anon_boxes(str(source), 1)
    saved = api.save_anon_boxes(str(source), 1, [])

    assert loaded["ok"] is False
    assert saved["ok"] is False
    assert sidecar.read_text(encoding="utf-8") == "{broken"


def test_manual_sidecar_rejects_non_list_payload(tmp_path):
    result = Api().save_preprocess_regions(str(tmp_path / "scan.pdf"), 1, {"bad": True})

    assert result["ok"] is False
    assert "listă" in result["error"]


def test_batch_anonymization_fails_closed_on_corrupt_manual_boxes(tmp_path):
    source = tmp_path / "privacy.pdf"
    (tmp_path / "privacy.pdf.anonboxes.json").write_text("{broken", encoding="utf-8")

    try:
        _load_manual_anon_boxes(str(source))
    except RuntimeError as error:
        assert "Nu pot citi zonele manuale" in str(error)
    else:
        raise AssertionError("sidecar-ul corupt nu trebuie ignorat")
