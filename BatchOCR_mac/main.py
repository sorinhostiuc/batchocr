"""macOS launcher for BatchOCR v4."""
from pathlib import Path
import sys

if __name__ == "__main__":
    import multiprocessing
    multiprocessing.freeze_support()

_parent = Path(__file__).resolve().parent.parent
if str(_parent) not in sys.path:
    sys.path.insert(0, str(_parent))

from common.main import run_cli


if __name__ == "__main__":
    sys.exit(run_cli())
