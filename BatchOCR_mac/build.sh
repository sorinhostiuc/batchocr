#!/usr/bin/env bash
set -euo pipefail

MODE="${1:-all}"
case "$MODE" in
  standard|all) ;;
  *) echo "Usage: ./build.sh [all|standard]" >&2; exit 2 ;;
esac

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROOT_DIR="$(cd "$SCRIPT_DIR/.." && pwd)"
VERSION="${BATCHOCR_VERSION:-$(tr -d '[:space:]' < "$ROOT_DIR/VERSION")}"
VERSION_TAG="${VERSION//./_}"
COMMON_DIR="$ROOT_DIR/common"
FRONTEND_DIR="$COMMON_DIR/frontend"
ARCH="$(uname -m)"
PKG_SCRIPT_TIMEOUT="${BATCHOCR_PKG_SCRIPT_TIMEOUT:-7200}"
TESS_LANG_CODES=(ron eng fra deu spa ita hun por nld pol ces slk ukr rus tur bul hrv srp ell lat)
TESS_LANG_TITLES=(
  "Romanian (ron)"
  "English (eng)"
  "French (fra)"
  "German (deu)"
  "Spanish (spa)"
  "Italian (ita)"
  "Hungarian (hun)"
  "Portuguese (por)"
  "Dutch (nld)"
  "Polish (pol)"
  "Czech (ces)"
  "Slovak (slk)"
  "Ukrainian (ukr)"
  "Russian (rus)"
  "Turkish (tur)"
  "Bulgarian (bul)"
  "Croatian (hrv)"
  "Serbian (srp)"
  "Greek (ell)"
  "Latin (lat)"
)
TESS_LANG_SELECTED=(true true false false false false false false false false false false false false false false false false false false)

cd "$SCRIPT_DIR"

case "$PKG_SCRIPT_TIMEOUT" in
  ""|*[!0-9]*)
    echo "BATCHOCR_PKG_SCRIPT_TIMEOUT must be a positive integer." >&2
    exit 1
    ;;
esac
if [[ "$PKG_SCRIPT_TIMEOUT" -le 0 ]]; then
  echo "BATCHOCR_PKG_SCRIPT_TIMEOUT must be a positive integer." >&2
  exit 1
fi

find_python() {
  if [[ -n "${PYTHON:-}" ]] && command -v "$PYTHON" >/dev/null 2>&1; then
    echo "$PYTHON"
    return
  fi
  for candidate in python3.12 python3.11 python3; do
    if command -v "$candidate" >/dev/null 2>&1; then
      if "$candidate" - <<'PY' >/dev/null 2>&1
import sys
raise SystemExit(0 if (3, 11) <= sys.version_info[:2] < (3, 14) else 1)
PY
      then
        command -v "$candidate"
        return
      fi
    fi
  done
  echo "Python 3.11, 3.12, or 3.13 is required." >&2
  exit 1
}

require_tool() {
  local name="$1"
  if ! command -v "$name" >/dev/null 2>&1; then
    echo "Missing required tool: $name" >&2
    exit 1
  fi
}

sign_app() {
  local app_path="$1"
  if command -v codesign >/dev/null 2>&1; then
    if [[ -n "${DEVELOPER_ID_APPLICATION:-}" ]]; then
      echo "==> Codesign app with Developer ID identity: $DEVELOPER_ID_APPLICATION"
      /usr/bin/codesign --force --deep --options runtime --sign "$DEVELOPER_ID_APPLICATION" "$app_path"
    else
      echo "==> Codesign app ad-hoc"
      /usr/bin/codesign --force --deep --sign - "$app_path"
    fi
  fi
}

notarize_if_configured() {
  local artifact="$1"
  if [[ -z "${APPLE_ID:-}" || -z "${APPLE_TEAM_ID:-}" || -z "${APPLE_APP_SPECIFIC_PASSWORD:-}" ]]; then
    return
  fi
  if ! command -v xcrun >/dev/null 2>&1; then
    echo "xcrun missing; skip notarization for $artifact" >&2
    return
  fi
  echo "==> Notarizing $artifact"
  xcrun notarytool submit "$artifact" \
    --apple-id "$APPLE_ID" \
    --team-id "$APPLE_TEAM_ID" \
    --password "$APPLE_APP_SPECIFIC_PASSWORD" \
    --wait
  xcrun stapler staple "$artifact"
}

create_postinstall_pkg() {
  local identifier="$1"
  local package_name="$2"
  local command_body="$3"
  local scripts_dir="$BUILD_DIR/pkg-scripts/$identifier"
  local package_path="$COMPONENT_DIR/$package_name"

  mkdir -p "$scripts_dir"
  cat > "$scripts_dir/postinstall" <<EOF
#!/bin/sh
set -eu
$command_body
exit 0
EOF
  chmod +x "$scripts_dir/postinstall"
  pkgbuild --nopayload \
    --identifier "$identifier" \
    --version "$VERSION" \
    --scripts "$scripts_dir" \
    "$package_path"
  set_pkg_script_timeout "$package_path" "$PKG_SCRIPT_TIMEOUT"
}

set_pkg_script_timeout() {
  local package_path="$1"
  local timeout="$2"
  local work_dir expanded_dir

  if [[ "$timeout" -eq 600 ]]; then
    return
  fi

  work_dir="$(mktemp -d "$BUILD_DIR/pkg-timeout.XXXXXX")"
  expanded_dir="$work_dir/pkg"
  pkgutil --expand "$package_path" "$expanded_dir"
  python - "$expanded_dir/PackageInfo" "$timeout" <<'PY'
import sys
import xml.etree.ElementTree as ET
path, timeout = sys.argv[1:]
tree = ET.parse(path)
for script in tree.findall(".//scripts/*"):
    script.set("timeout", timeout)
tree.write(path, encoding="utf-8", xml_declaration=True)
PY
  rm -f "$package_path"
  pkgutil --flatten "$expanded_dir" "$package_path"
  rm -rf "$work_dir"
}

emit_tesseract_language_outline() {
  local i code
  for i in "${!TESS_LANG_CODES[@]}"; do
    code="${TESS_LANG_CODES[$i]}"
    printf '    <line choice="tesslang.%s"/>\n' "$code"
  done
}

emit_tesseract_language_choices() {
  local i code title selected
  for i in "${!TESS_LANG_CODES[@]}"; do
    code="${TESS_LANG_CODES[$i]}"
    title="${TESS_LANG_TITLES[$i]}"
    selected="${TESS_LANG_SELECTED[$i]}"
    cat <<EOF
  <choice id="tesslang.$code" title="$title" description="Download Tesseract traineddata for $code." start_selected="$selected" start_enabled="true" start_visible="true">
    <pkg-ref id="$PKG_ID_PREFIX.tesslang.$code"/>
  </choice>
EOF
  done
}

emit_tesseract_language_pkg_refs() {
  local i code
  for i in "${!TESS_LANG_CODES[@]}"; do
    code="${TESS_LANG_CODES[$i]}"
    printf '  <pkg-ref id="%s.tesslang.%s" version="%s" onConclusion="none">%s-tesslang-%s.pkg</pkg-ref>\n' "$PKG_ID_PREFIX" "$code" "$VERSION" "$FILE_PREFIX" "$code"
  done
}

create_distribution_xml() {
  cat > "$BUILD_DIR/distribution.xml" <<EOF
<?xml version="1.0" encoding="utf-8"?>
<installer-gui-script minSpecVersion="1">
  <title>$APP_NAME $VERSION</title>
  <options customize="always" require-scripts="false" rootVolumeOnly="true" hostArchitectures="$ARCH"/>
  <domains enable_anywhere="false" enable_currentUserHome="false" enable_localSystem="true"/>
  <choices-outline>
    <line choice="app"/>
    <line choice="tesseract"/>
$(emit_tesseract_language_outline)
    <line choice="model.docling"/>
  </choices-outline>

  <choice id="app" title="$APP_NAME application" description="Install $APP_NAME.app." selected="true" enabled="false" visible="true">
    <pkg-ref id="$PKG_ID_PREFIX.app"/>
  </choice>
  <choice id="tesseract" title="Install Tesseract via Homebrew" description="Optional. Requires Homebrew on the Mac." start_selected="false" start_enabled="true" start_visible="true">
    <pkg-ref id="$PKG_ID_PREFIX.tesseract"/>
  </choice>
$(emit_tesseract_language_choices)
  <choice id="model.docling" title="Download Docling models" description="Download the Docling model files." start_selected="false" start_enabled="true" start_visible="true">
    <pkg-ref id="$PKG_ID_PREFIX.model.docling"/>
  </choice>

  <pkg-ref id="$PKG_ID_PREFIX.app" version="$VERSION" onConclusion="none">$FILE_PREFIX-app.pkg</pkg-ref>
  <pkg-ref id="$PKG_ID_PREFIX.tesseract" version="$VERSION" onConclusion="none">$FILE_PREFIX-tesseract.pkg</pkg-ref>
$(emit_tesseract_language_pkg_refs)
  <pkg-ref id="$PKG_ID_PREFIX.model.docling" version="$VERSION" onConclusion="none">$FILE_PREFIX-model-docling.pkg</pkg-ref>
</installer-gui-script>
EOF
}

build_product() {
  APP_NAME="BatchOCR"
  APP_IDENTIFIER="eu.paperio.batchocr"
  PKG_ID_PREFIX="eu.paperio.batchocr.pkg"
  FILE_PREFIX="BatchOCR"
  SPEC_FILE="BatchOCR_mac.spec"
  WORK_DIR="$SCRIPT_DIR/build"
  DIST_DIR="$SCRIPT_DIR/dist"
  BUILD_DIR="$SCRIPT_DIR/build_installer"
  PKG_OUT="$SCRIPT_DIR/installer_output/BatchOCR_v${VERSION_TAG}_mac_${ARCH}.pkg"
  DMG_OUT="$SCRIPT_DIR/installer_output/BatchOCR_v${VERSION_TAG}_mac_${ARCH}.dmg"
  COMPONENT_DIR="$BUILD_DIR/components"
  PKGROOT="$BUILD_DIR/pkgroot"
  DMGROOT="$BUILD_DIR/dmgroot"
  SUPPORT_DIR="$PKGROOT/Library/Application Support/$APP_NAME"
  RUNTIME_INSTALL_DIR="/Library/Application Support/$APP_NAME"
  APP_PATH="$DIST_DIR/$APP_NAME.app"

  echo "==> Build $APP_NAME app"
  rm -rf "$WORK_DIR" "$DIST_DIR" "$BUILD_DIR"
  python -m PyInstaller --noconfirm --clean \
    --workpath "$WORK_DIR" \
    --distpath "$DIST_DIR" \
    "$SPEC_FILE"

  if [[ ! -d "$APP_PATH" ]]; then
    echo "Missing app bundle: $APP_PATH" >&2
    exit 1
  fi
  sign_app "$APP_PATH"

  mkdir -p "$COMPONENT_DIR" "$PKGROOT/Applications" "$SUPPORT_DIR" "$DMGROOT" "$SCRIPT_DIR/installer_output"
  echo "==> Stage $APP_NAME and support files"
  ditto "$APP_PATH" "$PKGROOT/Applications/$APP_NAME.app"
  install -m 755 install_tesseract_homebrew.sh "$SUPPORT_DIR/install_tesseract_homebrew.sh"
  install -m 755 run_as_console_user.sh "$SUPPORT_DIR/run_as_console_user.sh"


  if command -v pkgbuild >/dev/null 2>&1 && command -v productbuild >/dev/null 2>&1; then
    echo "==> Build $APP_NAME component packages"
    pkgbuild --root "$PKGROOT" \
      --identifier "$PKG_ID_PREFIX.app" \
      --version "$VERSION" \
      --install-location "/" \
      "$COMPONENT_DIR/$FILE_PREFIX-app.pkg"

    create_postinstall_pkg \
      "$PKG_ID_PREFIX.tesseract" \
      "$FILE_PREFIX-tesseract.pkg" \
      "\"$RUNTIME_INSTALL_DIR/install_tesseract_homebrew.sh\""
    for i in "${!TESS_LANG_CODES[@]}"; do
      code="${TESS_LANG_CODES[$i]}"
      create_postinstall_pkg \
        "$PKG_ID_PREFIX.tesslang.$code" \
        "$FILE_PREFIX-tesslang-$code.pkg" \
        "\"$RUNTIME_INSTALL_DIR/install_tesseract_homebrew.sh\" --langs $code"
    done
    create_postinstall_pkg \
      "$PKG_ID_PREFIX.model.docling" \
      "$FILE_PREFIX-model-docling.pkg" \
      "\"$RUNTIME_INSTALL_DIR/run_as_console_user.sh\" \"/Applications/$APP_NAME.app/Contents/MacOS/$APP_NAME\" --download-models docling"


    create_distribution_xml
    PRODUCTBUILD_ARGS=(--distribution "$BUILD_DIR/distribution.xml" --package-path "$COMPONENT_DIR")
    if [[ -n "${DEVELOPER_ID_INSTALLER:-}" ]]; then
      PRODUCTBUILD_ARGS+=(--sign "$DEVELOPER_ID_INSTALLER")
    fi
    productbuild "${PRODUCTBUILD_ARGS[@]}" "$PKG_OUT"
    notarize_if_configured "$PKG_OUT"
  else
    echo "pkgbuild/productbuild missing; skip $APP_NAME .pkg installer" >&2
  fi

  echo "==> Build $APP_NAME DMG"
  ditto "$APP_PATH" "$DMGROOT/$APP_NAME.app"
  if [[ -f "$PKG_OUT" ]]; then
    cp "$PKG_OUT" "$DMGROOT/"
  fi
  ln -s /Applications "$DMGROOT/Applications"
  cp README_MAC.md "$DMGROOT/README_MAC.md"
  install -m 755 install_tesseract.command "$DMGROOT/Install Tesseract.command"
  install -m 755 install_tesseract_homebrew.sh "$DMGROOT/install_tesseract_homebrew.sh"
  hdiutil create -volname "$APP_NAME $VERSION" -srcfolder "$DMGROOT" -ov -format UDZO "$DMG_OUT"
  notarize_if_configured "$DMG_OUT"

  echo " App: $APP_PATH"
  [[ -f "$PKG_OUT" ]] && echo " PKG: $PKG_OUT"
  echo " DMG: $DMG_OUT"
}

echo "============================================"
echo " Build BatchOCR macOS $VERSION [$ARCH] [$MODE]"
echo "============================================"

require_tool npm
require_tool hdiutil
require_tool pkgbuild
require_tool productbuild
require_tool pkgutil
require_tool ditto
PYTHON_BIN="$(find_python)"
echo "Python: $PYTHON_BIN"

if [[ ! -d .venv ]]; then
  "$PYTHON_BIN" -m venv .venv
fi
source .venv/bin/activate

echo "==> Install Python build dependencies"
python -m pip install --upgrade pip
python -m pip install -r requirements.txt "pyinstaller>=6.0"

echo "==> Build frontend"
pushd "$FRONTEND_DIR" >/dev/null
if [[ -f package-lock.json ]]; then
  npm ci
else
  npm install
fi
npm run build
popd >/dev/null

test -f "$COMMON_DIR/dist_frontend/index.html"
test -f "$COMMON_DIR/dist_frontend/preview.html"

echo "==> Validate Python sources"
python -m py_compile main.py "$COMMON_DIR/main.py" "$COMMON_DIR/ocr_engines.py"
chmod +x install_tesseract_homebrew.sh install_tesseract.command run_as_console_user.sh

build_product

echo "============================================"
echo " Build complete."
echo "============================================"
