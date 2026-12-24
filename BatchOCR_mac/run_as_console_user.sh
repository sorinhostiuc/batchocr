#!/usr/bin/env bash
set -euo pipefail

# Installer scripts run as root; model caches belong to the logged-in user.
if [[ "$#" -eq 0 ]]; then
  echo "Usage: run_as_console_user.sh command [arguments...]" >&2
  exit 2
fi
if [[ "$(id -u)" -ne 0 ]]; then
  exec "$@"
fi
console_user="$(/usr/bin/stat -f%Su /dev/console)"
if [[ -z "$console_user" || "$console_user" == "root" || "$console_user" == "loginwindow" ]]; then
  echo "A logged-in user is required to download personal OCR models." >&2
  exit 1
fi
console_uid="$(id -u "$console_user")"
exec /bin/launchctl asuser "$console_uid" /usr/bin/sudo -H -u "$console_user" -- "$@"
