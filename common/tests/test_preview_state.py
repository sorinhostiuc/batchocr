import json
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace

import pytest

from common.api import Api
from common import preview_state


@pytest.fixture(autouse=True)
def isolated_state(tmp_path, monkeypatch):
    monkeypatch.setenv("BATCHOCR_DATA_DIR", str(tmp_path / "state"))


def test_page_selection_and_rotation_survive_different_api_instances_and_restart(tmp_path):
    path = str(tmp_path / "book.pdf")
    api = Api()
    assert api.load_preview_state(path) == {"ok": True, "found": False, "state": {"includedPages": None, "rotations": {}}}
    scripts = []
    api._main_window = SimpleNamespace(evaluate_js=scripts.append)
    api._preview_window = SimpleNamespace(evaluate_js=scripts.append)
    state = {"includedPages": [4,2,2], "rotations": {"2":90,"4":-90}}
    saved = api.save_preview_state(path,state)
    assert saved["ok"]
    assert len(scripts) == 2
    assert "__batchocrPreviewStateChanged" in scripts[0]
    loaded = Api().load_preview_state(path)
    assert loaded["state"] == {"includedPages":[2,4],"rotations":{"2":90,"4":270}}
    assert not (tmp_path / "book.pdf.preview.json").exists()
    assert api.save_preview_state(path,{"includedPages":[],"rotations":{}})["ok"]
    assert Api().load_preview_state(path)["state"]["includedPages"] == []


def test_parallel_window_saves_preserve_other_document_selections(tmp_path):
    def save(index):
        return Api().save_preview_state(str(tmp_path/f"{index}.pdf"),{"includedPages":[index+1],"rotations":{}})
    with ThreadPoolExecutor(max_workers=8) as pool:
        assert all(result["ok"] for result in pool.map(save,range(25)))
    for index in range(25):
        assert Api().load_preview_state(str(tmp_path/f"{index}.pdf"))["state"]["includedPages"] == [index+1]


@pytest.mark.parametrize("state", [[],{"includedPages":[0]},{"includedPages":[True]},{"includedPages":[1.5]},{"rotations":{"1":45}},{"rotations":{"0":90}}])
def test_invalid_page_controls_do_not_overwrite_saved_selection(tmp_path,state):
    path=str(tmp_path/"book.pdf")
    original={"includedPages":[2],"rotations":{"2":180}}
    api=Api()
    assert api.save_preview_state(path,original)["ok"]
    assert not api.save_preview_state(path,state)["ok"]
    assert api.load_preview_state(path)["state"] == original


def test_corrupted_selection_storage_is_reported_and_preserved(tmp_path):
    path=tmp_path/"state"/"preview_state.json"
    path.parent.mkdir(parents=True)
    path.write_text("broken",encoding="utf-8")
    api=Api()
    assert not api.load_preview_state("book.pdf")["ok"]
    assert not api.save_preview_state("book.pdf",{"includedPages":None})["ok"]
    assert path.read_text(encoding="utf-8") == "broken"


def test_failed_popup_save_blocks_other_window_from_starting_with_old_selection(tmp_path,monkeypatch):
    path=str(tmp_path/"book.pdf");api=Api()
    assert api.save_preview_state(path,{"includedPages":[1]})["ok"]
    original_write=preview_state.write_json_atomic
    def denied(*args,**kwargs): raise PermissionError("disk unavailable")
    monkeypatch.setattr(preview_state,"write_json_atomic",denied)
    assert not api.save_preview_state(path,{"includedPages":[2]})["ok"]
    assert not Api().load_preview_state(path)["ok"]
    monkeypatch.setattr(preview_state,"write_json_atomic",original_write)
    assert api.save_preview_state(path,{"includedPages":[2]})["ok"]
    assert Api().load_preview_state(path)["state"]["includedPages"] == [2]


@pytest.mark.parametrize("rotation,duplex,page,expected", [(90,"none",1,90),(270,"even180",2,90),(0,"odd180",1,180)])
def test_engine_comparison_passes_selected_rotation_and_duplex_pixels_to_engine(tmp_path,monkeypatch,rotation,duplex,page,expected):
    import numpy as np
    from PIL import Image
    from common import api as api_module, ocr_engines
    from common.geometry import matrix_for_rotation, transform_bbox
    pixels=np.full((120,200),255,dtype=np.uint8);pixels[30:50,60:100]=0
    path=tmp_path/"compare.tiff"
    image=Image.fromarray(pixels);image.save(path,save_all=True,append_images=[image.copy()])
    observed=[]
    def process(path):
        with Image.open(path) as rendered:
            ys,xs=np.where(np.asarray(rendered.convert("L"))<128)
            observed.append([xs.min(),ys.min(),xs.max()-xs.min()+1,ys.max()-ys.min()+1])
        return SimpleNamespace(text="recognized",pages=[SimpleNamespace(words=[{"confidence":83},{"confidence":97}],paragraphs=[])])
    monkeypatch.setattr(ocr_engines,"get_engine",lambda *args,**kwargs:SimpleNamespace(process_pdf_paged=process))
    monkeypatch.setattr(api_module,"list_engines_fast",lambda:{"rapidocr":True})
    result=Api().compare_engines_on_page(str(path),page,["rapidocr"],preprocessing_options={"enabled":False,"duplexRotate":duplex},rotation=rotation)
    assert result["ok"]
    assert observed[0] == pytest.approx(transform_bbox([60,30,40,20],matrix_for_rotation(200,120,expected)))
    assert result["results"][0]["avg_confidence"] == 0.9
