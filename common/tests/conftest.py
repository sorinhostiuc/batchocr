import sys
import os
import tempfile
import atexit

# Repo-ul e partajat Mac<->Windows; .pyc-urile compilate pe o platformă strică
# traceback-urile pe cealaltă (căi inexistente). Nu scriem bytecode din teste.
sys.dont_write_bytecode = True

# Modules resolve persistent paths at import time. Isolate them before test
# collection imports the application so tests cannot replace real job history.
_test_data = tempfile.TemporaryDirectory(prefix="batchocr-tests-", ignore_cleanup_errors=True)
os.environ["BATCHOCR_DATA_DIR"] = _test_data.name
atexit.register(_test_data.cleanup)
