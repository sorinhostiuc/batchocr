import os
from pathlib import Path
import shutil
import subprocess
import sys
import xml.etree.ElementTree as ET

import pytest

ROOT = Path(__file__).resolve().parents[2]


def bash_executable():
    candidates = [r"C:\Program Files\Git\bin\bash.exe"] if os.name == "nt" else []
    candidates.append(shutil.which("bash"))
    for value in candidates:
        if value and Path(value).is_file():
            return str(value)
    pytest.skip("Bash is unavailable")


def test_windows_launcher_tolerates_windowed_standard_streams(tmp_path):
    # Exercise the actual launcher with a probe replacing only the application.
    script = r'''
import runpy, sys, types
events = []
import multiprocessing
def freeze_probe():
    sys.stdout.write("worker probe")
    sys.stderr.flush()
    events.append("freeze")
multiprocessing.freeze_support = freeze_probe
entry = types.ModuleType("common.main")
def probe():
    assert events == ["freeze"]
    sys.stdout.write("probe")
    sys.stderr.flush()
    return 0
entry.run_cli = probe
sys.modules["common.main"] = entry
sys.stdout = sys.stderr = None
runpy.run_path(sys.argv[1], run_name="__main__")
'''
    result = subprocess.run([sys.executable, "-c", script, str(ROOT / "BatchOCR_win/main.py")], capture_output=True, timeout=20)
    assert result.returncode == 0, result.stderr.decode(errors="replace")


def test_mac_startup_keeps_safe_multiprocessing_defaults():
    # Execute the real early startup on a simulated Darwin platform. Native
    # Cocoa worker spawning still needs a macOS runtime validation.
    script = r'''
import multiprocessing, os, pathlib, sys
source = pathlib.Path(sys.argv[1]).read_text(encoding="utf-8")
startup = source.split("\nimport json\n", 1)[0]
os.environ.pop("OBJC_DISABLE_INITIALIZE_FORK_SAFETY", None)
def forbidden(*args, **kwargs):
    raise AssertionError("Startup must not override the multiprocessing context")
multiprocessing.set_start_method = forbidden
sys.platform = "darwin"
exec(compile(startup, sys.argv[1], "exec"), {"__name__": "common.main", "__package__": "common", "__file__": sys.argv[1]})
assert "OBJC_DISABLE_INITIALIZE_FORK_SAFETY" not in os.environ
'''
    result = subprocess.run([sys.executable, "-c", script, str(ROOT / "common/main.py")], capture_output=True, text=True, timeout=20)
    assert result.returncode == 0, result.stderr


@pytest.mark.skipif(sys.platform != "win32", reason="Exercises CPython's native Win32 fallback")
def test_windows_startup_bypasses_blocking_optional_wmi_probe():
    script = r'''
import os, pathlib, platform, sys, types
source = pathlib.Path(sys.argv[1]).read_text(encoding="utf-8")
startup = source.split("\nimport json\n", 1)[0]
if not hasattr(platform, "_wmi"):
    raise SystemExit(0)
def forbidden(*args):
    raise AssertionError("Windows startup queried WMI")
platform._wmi = types.SimpleNamespace(exec_query=forbidden)
platform._uname_cache = None
os.environ.pop("PROCESSOR_ARCHITEW6432", None)
os.environ["PROCESSOR_ARCHITECTURE"] = "AMD64"
exec(compile(startup, sys.argv[1], "exec"), {"__name__": "common.main", "__package__": "common", "__file__": sys.argv[1]})
assert platform.system() == "Windows"
assert platform.win32_ver()[1]
assert platform.machine() == "AMD64"
'''
    result = subprocess.run([sys.executable, "-c", script, str(ROOT / "common/main.py")], capture_output=True, text=True, timeout=20)
    assert result.returncode == 0, result.stderr


def test_mac_distribution_and_component_scripts_use_current_product(tmp_path):
    # Run real packaging functions with macOS command stubs, not a native app.
    source = (ROOT / "BatchOCR_mac/build.sh").read_text(encoding="utf-8")
    functions = source[source.index("create_postinstall_pkg() {"):source.index('echo "============================================"')]
    work = tmp_path / "build"
    work.mkdir()
    script = tmp_path / "package-functions.sh"
    script.write_text('''#!/usr/bin/env bash
set -euo pipefail
ROOT="$1"
BUILD_DIR="$ROOT/build"
COMPONENT_DIR="$BUILD_DIR/components"
VERSION="4.0.0"
ARCH="arm64"
APP_NAME="BatchOCR"
PKG_ID_PREFIX="eu.paperio.batchocr.pkg"
FILE_PREFIX="BatchOCR"
PKG_SCRIPT_TIMEOUT=600
TESS_LANG_CODES=(ron eng)
TESS_LANG_TITLES=(Romanian English)
TESS_LANG_SELECTED=(true true)
mkdir -p "$COMPONENT_DIR"
pkgbuild() { touch "${@: -1}"; }
''' + functions + '''
create_distribution_xml
create_postinstall_pkg "test.model" "model.pkg" '"/Library/Application Support/BatchOCR/run_as_console_user.sh" "/Applications/BatchOCR.app/Contents/MacOS/BatchOCR" --download-models docling'
''', encoding="utf-8", newline="\n")
    result = subprocess.run([bash_executable(), str(script), str(tmp_path)], capture_output=True, text=True, timeout=30)
    assert result.returncode == 0, result.stderr
    tree = ET.parse(work / "distribution.xml")
    choices = {node.attrib["id"] for node in tree.findall("choice")}
    assert choices == {"app", "tesseract", "tesslang.ron", "tesslang.eng", "model.docling"}
    refs = {node.attrib["id"] for node in tree.findall("pkg-ref")}
    assert "eu.paperio.batchocr.pkg.model.docling" in refs
    postinstall = (work / "pkg-scripts/test.model/postinstall").read_text()
    assert "run_as_console_user.sh" in postinstall
    assert "--download-models docling" in postinstall


def test_mac_timeout_is_added_when_package_has_no_timeout(tmp_path):
    source = (ROOT / "BatchOCR_mac/build.sh").read_text(encoding="utf-8")
    embedded = source.split('python - "$expanded_dir/PackageInfo" "$timeout" <<\'PY\'\n', 1)[1].split("\nPY", 1)[0]
    package = tmp_path / "PackageInfo"
    package.write_text('<pkg-info><scripts><postinstall file="./postinstall"/></scripts></pkg-info>', encoding="utf-8")
    result = subprocess.run([sys.executable, "-c", embedded, str(package), "7200"], capture_output=True, text=True, timeout=20)
    assert result.returncode == 0, result.stderr
    assert ET.parse(package).find(".//postinstall").get("timeout") == "7200"


def test_mac_helper_preserves_command_arguments(tmp_path):
    if os.name != "nt" and os.getuid() == 0:
        pytest.skip("Console-user branch requires macOS")
    script = tmp_path / "command.sh"
    script.write_text('#!/usr/bin/env bash\nprintf "%s\\n" "$@"\n', encoding="utf-8", newline="\n")
    helper = tmp_path / "run_as_console_user.sh"
    helper.write_text((ROOT / "BatchOCR_mac/run_as_console_user.sh").read_text(encoding="utf-8"), encoding="utf-8", newline="\n")
    result = subprocess.run([bash_executable(), helper.as_posix(), Path(bash_executable()).as_posix(), script.as_posix(), "argument with spaces", "literal;value"], capture_output=True, text=True, timeout=20)
    assert result.returncode == 0, result.stderr
    assert result.stdout.splitlines() == ["argument with spaces", "literal;value"]


@pytest.mark.parametrize("console_user", ["desktopuser", "root", "loginwindow", ""])
def test_mac_installer_model_download_uses_console_user(tmp_path, console_user):
    helper = tmp_path / "run_as_console_user.sh"
    helper.write_text((ROOT / "BatchOCR_mac/run_as_console_user.sh").read_text(encoding="utf-8"), encoding="utf-8", newline="\n")
    # Stub only system identity/exec calls; source the complete production helper.
    # No macOS command or privileged process is executed on the test machine.
    probe = tmp_path / "probe-console-user.sh"
    probe.write_text('''#!/usr/bin/env bash
id() { if [[ "$#" -eq 1 ]]; then printf '0\\n'; else printf '501\\n'; fi; }
function /usr/bin/stat { printf '%s\\n' "$CONSOLE_USER"; }
exec() { printf '%s\\n' "$@"; }
source "$1" '/Applications/BatchOCR.app/Contents/MacOS/BatchOCR' --download-models docling
''', encoding="utf-8", newline="\n")
    env = dict(os.environ, CONSOLE_USER=console_user)
    result = subprocess.run([bash_executable(), probe.as_posix(), helper.as_posix()], env=env, capture_output=True, text=True, timeout=20)
    if console_user != "desktopuser":
        assert result.returncode != 0
        assert not result.stdout
    else:
        assert result.returncode == 0, result.stderr
        assert result.stdout.splitlines() == [
            "/bin/launchctl", "asuser", "501", "/usr/bin/sudo", "-H", "-u", "desktopuser", "--",
            "/Applications/BatchOCR.app/Contents/MacOS/BatchOCR", "--download-models", "docling",
        ]
