#!/usr/bin/env bash
# Zet "Foto's uitzoeken" tussen je apps in Fedora.
set -euo pipefail
here="$(dirname "$(readlink -f "$0")")"
apps="${XDG_DATA_HOME:-$HOME/.local/share}/applications"
mkdir -p "$apps"
cat > "$apps/nl.danielmosss.FotosUitzoeken.desktop" <<EOF
[Desktop Entry]
Type=Application
Name=Foto's uitzoeken
Exec="$here/start.sh"
Icon=image-x-generic
Categories=Graphics;Photography;
EOF
echo "Klaar. Zoek in je apps naar: Foto's uitzoeken"
