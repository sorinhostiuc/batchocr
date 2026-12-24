#!/usr/bin/env bash
set -euo pipefail

DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
CANDIDATES=(
  "$DIR/install_tesseract_homebrew.sh"
  "/Library/Application Support/BatchOCR/install_tesseract_homebrew.sh"
)

SCRIPT=""
for candidate in "${CANDIDATES[@]}"; do
  if [[ -f "$candidate" ]]; then
    SCRIPT="$candidate"
    break
  fi
done

if [[ -z "$SCRIPT" ]]; then
  echo "Cannot find install_tesseract_homebrew.sh." >&2
  read -r -p "Press Enter to close..."
  exit 1
fi

/bin/bash "$SCRIPT" --langs ron,eng
echo "Done."
read -r -p "Press Enter to close..."
