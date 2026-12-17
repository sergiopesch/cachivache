#!/usr/bin/env bash
# Regenerate transparent PNGs from the original paths using Inkscape.
set -euo pipefail
cd "$(dirname "$0")"
app=io.github.sergiopesch.Cachivache

for size in 16 24 32 48 64 128 256 512; do
    dest="hicolor/${size}x${size}/apps"
    mkdir -p "$dest"
    inkscape "hicolor/scalable/apps/$app.svg" -w "$size" -o "$dest/$app.png"
done
mkdir -p ../../brand
for mode in light dark; do
    inkscape "../../cachivache-$mode.svg" -w 1024 -o "../../brand/cachivache-$mode.png"
done

# Also ship the vector set when the desktop is packaged on its own.
for folder in scalable/apps scalable/status symbolic/apps; do
    cp "hicolor/$folder/$app"*.svg "../../../clients/linux/desktop/icons/hicolor/$folder/"
done
