#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$(readlink -f "$0")")"
# De Python van Fedora zelf: alleen die kent python3-gobject.
if ! /usr/bin/python3 -c 'import gi; gi.require_version("Gtk", "4.0")' 2>/dev/null; then
  echo "Installeer eerst: sudo dnf install python3-gobject gtk4" >&2
  exit 1
fi
exec /usr/bin/python3 footselect.py
