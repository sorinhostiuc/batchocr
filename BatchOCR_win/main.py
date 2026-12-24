"""Windows launcher for BatchOCR v4."""
from pathlib import Path
import os
import sys

# Windowed Windows executables have no standard streams. Some OCR libraries
# call flush()/write() unconditionally, including in spawned workers.
if sys.stdout is None:
    sys.stdout = open(os.devnull, "w", encoding="utf-8")
if sys.stderr is None:
    sys.stderr = open(os.devnull, "w", encoding="utf-8")

_parent = Path(__file__).resolve().parent.parent
if str(_parent) not in sys.path:
    sys.path.insert(0, str(_parent))

# Select optional CUDA before ML imports, including in spawned workers.
from common.gpu_runtime import bootstrap
_runtime_exit = bootstrap()
if _runtime_exit is not None:
    sys.exit(_runtime_exit)

# Frozen worker processes must branch before importing the GUI and OCR stack.
if __name__ == "__main__":
    import multiprocessing
    multiprocessing.freeze_support()

from common.main import run_cli


if __name__ == "__main__":
    sys.exit(run_cli())
