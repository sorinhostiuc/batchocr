from pathlib import Path

from common.api import Api
from common.batch_processor import MsgComplete, MsgFileUpdate, MsgFilesDiscovered, PDFFile, Status


def test_api_status_exposes_structured_page_progress(tmp_path):
    api = Api()
    source = tmp_path / "a.pdf"
    dest_base = tmp_path / "out" / "a"

    api._queue.put(MsgFilesDiscovered([
        PDFFile(path=source, relative_path="a.pdf", dest_base=dest_base),
    ]))
    api._queue.put(MsgFileUpdate(
        index=0,
        status=Status.PROCESSING,
        label="OCR",
        progress=37,
        processed_units=1,
        total_units=4,
        current_page=2,
    ))
    api._queue.put(MsgComplete())

    api._drain_queue()
    state = api.get_status()

    assert state["updates"][0]["processedUnits"] == 1
    assert state["updates"][0]["totalUnits"] == 4
    assert state["updates"][0]["currentPage"] == 2
