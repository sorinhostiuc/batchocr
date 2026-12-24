#!/usr/bin/env bash
set -euo pipefail

LANGS=()

add_langs() {
  local raw="${1:-}"
  raw="${raw//+/ }"
  raw="${raw//,/ }"
  for code in $raw; do
    [[ -n "$code" ]] && LANGS+=("$code")
  done
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --lang|--langs|--languages)
      shift
      add_langs "${1:-}"
      ;;
    --lang=*)
      add_langs "${1#*=}"
      ;;
    --langs=*|--languages=*)
      add_langs "${1#*=}"
      ;;
    *)
      add_langs "$1"
      ;;
  esac
  shift || true
done

BREW=""
for candidate in /opt/homebrew/bin/brew /usr/local/bin/brew; do
  if [[ -x "$candidate" ]]; then
    BREW="$candidate"
    break
  fi
done
if [[ -z "$BREW" ]] && command -v brew >/dev/null 2>&1; then
  BREW="$(command -v brew)"
fi

if [[ -z "$BREW" ]]; then
  echo "Homebrew is required to install Tesseract automatically." >&2
  echo "Install Homebrew, then run: brew install tesseract" >&2
  exit 1
fi

run_brew_install() {
  if [[ "${EUID:-$(id -u)}" -eq 0 ]]; then
    local console_user
    console_user="$(/usr/bin/stat -f%Su /dev/console)"
    if [[ -n "$console_user" && "$console_user" != "root" && "$console_user" != "loginwindow" ]]; then
      /usr/bin/su - "$console_user" -c "\"$BREW\" install tesseract"
    else
      echo "Cannot determine console user for Homebrew install." >&2
      exit 1
    fi
  else
    "$BREW" install tesseract
  fi
}

if command -v tesseract >/dev/null 2>&1; then
  echo "Tesseract is already installed: $(command -v tesseract)"
else
  run_brew_install
fi

if [[ "${#LANGS[@]}" -eq 0 ]]; then
  exit 0
fi

find_tessdata_dir() {
  local brew_root=""
  brew_root="$(cd "$(dirname "$BREW")/.." && pwd)"
  local prefix=""
  prefix="$("$BREW" --prefix tesseract 2>/dev/null || true)"
  for candidate in \
    "$prefix/share/tessdata" \
    "$brew_root/share/tessdata" \
    "$brew_root/opt/tesseract/share/tessdata" \
    "$brew_root/share/tessdata_fast"; do
    if [[ -n "$candidate" && -d "$candidate" ]]; then
      echo "$candidate"
      return
    fi
  done
  if [[ -n "$prefix" ]]; then
    echo "$prefix/share/tessdata"
  else
    echo "$brew_root/share/tessdata"
  fi
}

TESSDATA_DIR="$(find_tessdata_dir)"
mkdir -p "$TESSDATA_DIR"
BASE_URL="https://github.com/tesseract-ocr/tessdata_fast/raw/main"

for code in "${LANGS[@]}"; do
  code="$(printf '%s' "$code" | tr '[:upper:]' '[:lower:]')"
  if [[ ! "$code" =~ ^[a-z0-9_]+$ ]]; then
    echo "Invalid Tesseract language code: $code" >&2
    exit 1
  fi
  dest="$TESSDATA_DIR/$code.traineddata"
  if [[ -s "$dest" ]]; then
    echo "Tesseract language already installed: $code"
    continue
  fi
  tmp="$dest.tmp.$$"
  echo "Downloading Tesseract language: $code"
  curl -fL --retry 3 --connect-timeout 20 "$BASE_URL/$code.traineddata" -o "$tmp"
  mv "$tmp" "$dest"
  chmod 644 "$dest"
done
