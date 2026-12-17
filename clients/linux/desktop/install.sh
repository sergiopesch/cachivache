#!/usr/bin/env bash
# Install Cachivache as a desktop app for this user: an app in the app grid,
# an icon on the desktop, and the top bar icon when it runs. User-level only:
# no sudo, no system settings. Run it again to update; --uninstall removes it.
#
#   clients/linux/desktop/install.sh [--checkout DIR] [--no-desktop-icon] [--force-config]
#   clients/linux/desktop/install.sh --uninstall
#
# The services it starts are read from ~/.config/cachivache/app.toml, which
# is written only when missing (or with --force-config). Settings for that
# first write come from the environment:
#   CACHIVACHE_BRAIN_PORT   (8792)   CACHIVACHE_BRAIN_ARGS  (planner flags, e.g. "--provider openai:gpt-6.1-terra")
#   CACHIVACHE_WHISPER_SERVER, CACHIVACHE_WHISPER_MODEL, CACHIVACHE_WHISPER_PORT (8178)
#       local speech to text is required: voice never leaves the machine by default
#   CACHIVACHE_MODE         (dry-run)  "background" lets requests act for real
#   CACHIVACHE_RUNS_DIR     (unset)    per-turn timing logs from the brain; they
#                                      include what was said, so they are opt-in
set -euo pipefail

APP_ID=io.github.sergiopesch.Cachivache
here=$(cd "$(dirname "$0")" && pwd)
checkout=$(cd "$here/../../.." && pwd)
desktop_icon=1
force_config=0
uninstall=0
while [ $# -gt 0 ]; do
  case "$1" in
    --checkout) checkout=$(cd "$2" && pwd); shift 2 ;;
    --no-desktop-icon) desktop_icon=0; shift ;;
    --force-config) force_config=1; shift ;;
    --uninstall) uninstall=1; shift ;;
    -h|--help) sed -n '2,15p' "$0"; exit 0 ;;
    *) echo "unknown option: $1" >&2; exit 2 ;;
  esac
done

data=${XDG_DATA_HOME:-$HOME/.local/share}
config=${XDG_CONFIG_HOME:-$HOME/.config}
state=${XDG_STATE_HOME:-$HOME/.local/state}
app_dir=$data/cachivache/app
entry=$data/applications/$APP_ID.desktop
icons=$data/icons/hicolor
desk=$(xdg-user-dir DESKTOP 2>/dev/null || echo "$HOME/Desktop")
desk_entry=$desk/$APP_ID.desktop

say() { printf '%s\n' "$*"; }

manifest=$data/cachivache/installed.txt # every file this installer wrote, for --uninstall
ours() { [ -f "$1" ] && grep -q '^X-Cachivache-App=true' "$1"; }

backup() { # keep a file we did not write, once
  if [ -e "$1" ] && ! ours "$1" && [ ! -e "$1.before-app" ]; then
    cp -p "$1" "$1.before-app"
    say "kept the old $(basename "$1") as $1.before-app"
  fi
}

if [ "$uninstall" = 1 ]; then
  if [ -x "$app_dir/cachivache-app" ]; then "$app_dir/cachivache-app" --quit 2>/dev/null || true; fi
  # Only what the manifest lists; an app entry only if it still carries our mark.
  if [ -f "$manifest" ]; then
    while IFS= read -r f; do
      case "$f" in
        *.desktop) ours "$f" && rm -f "$f" && say "removed $f" ;;
        *) [ -f "$f" ] && rm -f "$f" ;;
      esac
    done < "$manifest"
    rm -f "$manifest"
  fi
  ours "$config/autostart/$APP_ID.desktop" && rm -f "$config/autostart/$APP_ID.desktop"
  for f in "$entry" "$desk_entry"; do
    if [ -f "$f.before-app" ] && [ ! -e "$f" ]; then mv "$f.before-app" "$f"; say "restored the previous $f"; fi
  done
  rm -rf "$app_dir"
  say "Cachivache app removed (settings in $config/cachivache and logs in $state/cachivache kept)."
  exit 0
fi

py=${CACHIVACHE_PYTHON:-/usr/bin/python3}
if ! "$py" -c 'import gi; gi.require_version("Gio", "2.0"); from gi.repository import Gio' 2>/dev/null; then
  echo "$py has no PyGObject (python3-gi); Ubuntu installs it by default" >&2
  exit 1
fi
if ! "$py" -c 'import gi; gi.require_version("Gtk", "4.0"); gi.require_version("Adw", "1")' 2>/dev/null; then
  say "note: GTK 4 / libadwaita not found, so there is no status window (top bar icon only)"
fi
if ! "$py" -c 'import gi; gi.require_version("WebKit", "6.0")' 2>/dev/null; then
  say "note: WebKitGTK 6.0 not found (Ubuntu: gir1.2-webkit-6.0), so answers stay as notifications, no card window"
fi

# 1. The app itself, copied so a worktree switch never breaks the running app.
rm -rf "$app_dir.new"
mkdir -p "$app_dir.new"
cp -r "$here/cachivache_desktop" "$here/cachivache_app.py" "$here/cachivache-app" "$app_dir.new/"
# The stage page (ADR 0004): bridge plus Codex's card renderer, served locally.
cp -r "$here/stage" "$app_dir.new/stage"
# Prefer the full theme with raster sizes over the standalone SVG set.
src_icons=$here/icons
[ -d "$checkout/assets/linux/icons/hicolor" ] && src_icons=$checkout/assets/linux/icons
cp -r "$src_icons" "$app_dir.new/icons"
find "$app_dir.new" -name __pycache__ -prune -exec rm -rf {} +
rm -rf "$app_dir" && mv "$app_dir.new" "$app_dir"
launcher=$app_dir/cachivache-app

# 2. Icons into the user's theme: only the files the chosen set ships.
mkdir -p "$icons" "$(dirname "$manifest")"
old_manifest=$(cat "$manifest" 2>/dev/null || true)
: > "$manifest.new"
while IFS= read -r f; do
  f=${f#./}
  mkdir -p "$icons/$(dirname "$f")"
  cp "$src_icons/hicolor/$f" "$icons/$f"
  echo "$icons/$f" >> "$manifest.new"
done < <(cd "$src_icons/hicolor" && find . -type f \( -name "$APP_ID.*" -o -name "$APP_ID-*" \))
# Icons an earlier install wrote that this set no longer ships.
while IFS= read -r f; do
  case "$f" in "$icons"/*) grep -qxF "$f" "$manifest.new" || rm -f "$f" ;; esac
done <<< "$old_manifest"
touch "$icons" 2>/dev/null || true

# 3. The app entry. Its id is the one the client registers with GNOME's
#    portals, so the shortcuts GNOME saved for Cachivache stay attached.
mkdir -p "$(dirname "$entry")"
backup "$entry"
exe=${launcher//\\/\\\\}
exe=${exe//\"/\\\"}
cat > "$entry.tmp" <<ENTRY
[Desktop Entry]
Type=Application
Name=Cachivache
GenericName=Voice assistant
Comment=Talk to your computer: it listens, acts and shows the result
Exec="$exe"
Icon=$APP_ID
Terminal=false
StartupNotify=true
StartupWMClass=$APP_ID
Categories=Utility;Accessibility;
Keywords=voice;assistant;speech;talk;
Actions=quit;
X-Cachivache-App=true

[Desktop Action quit]
Name=Quit Cachivache
Exec="$exe" --quit
ENTRY
mv "$entry.tmp" "$entry"
echo "$entry" >> "$manifest.new"
command -v update-desktop-database >/dev/null && update-desktop-database -q "$(dirname "$entry")" 2>/dev/null || true
say "app entry: $entry"

# 4. An icon on the desktop (Ubuntu's desktop icons need it marked trusted).
if [ "$desktop_icon" = 1 ] && [ -d "$desk" ]; then
  backup "$desk_entry"
  cp "$entry" "$desk_entry"
  chmod +x "$desk_entry"
  gio set "$desk_entry" metadata::trusted true 2>/dev/null || true
  echo "$desk_entry" >> "$manifest.new"
  say "desktop icon: $desk_entry"
fi

mv "$manifest.new" "$manifest"

# 5. Settings, written once.
cfg=$config/cachivache/app.toml
if [ ! -f "$cfg" ] || [ "$force_config" = 1 ]; then
  mkdir -p "$(dirname "$cfg")"
  port=${CACHIVACHE_BRAIN_PORT:-8792}
  wport=${CACHIVACHE_WHISPER_PORT:-8178}
  wserver=${CACHIVACHE_WHISPER_SERVER:-$(command -v whisper-server || true)}
  wmodel=${CACHIVACHE_WHISPER_MODEL:-}
  mode=${CACHIVACHE_MODE:-dry-run}
  case "$mode" in dry-run|background|guide) ;; *) echo "CACHIVACHE_MODE must be dry-run, background or guide" >&2; exit 2 ;; esac
  # Speech is transcribed on this machine; without a local Whisper the
  # client would refuse every recording, so stop here instead.
  if [ -z "$wserver" ] || [ ! -x "$wserver" ] || [ -z "$wmodel" ] || [ ! -f "$wmodel" ]; then
    echo "Local speech to text is needed: set CACHIVACHE_WHISPER_SERVER (whisper.cpp's whisper-server)" >&2
    echo "and CACHIVACHE_WHISPER_MODEL (a ggml model file), then run this again." >&2
    exit 1
  fi
  q() { local s=${1//\\/\\\\}; s=${s//\"/\\\"}; printf '"%s"' "$s"; }
  list() { local out="" a; for a in "$@"; do out+="${out:+, }$(q "$a")"; done; printf '[%s]' "$out"; }
  brain=()
  [ -x "$checkout/scripts/linux/with-keys.sh" ] && brain+=("$checkout/scripts/linux/with-keys.sh")
  brain+=("$checkout/.venv/bin/freefall" serve --port "$port")
  # shellcheck disable=SC2206  # split the planner flags on purpose
  extra=(${CACHIVACHE_BRAIN_ARGS:-})
  brain+=(--stt whisper-local "${extra[@]}")
  [ -n "${CACHIVACHE_RUNS_DIR:-}" ] && brain+=(--runs-dir "$CACHIVACHE_RUNS_DIR")
  {
    echo "# Cachivache desktop app settings (clients/linux/desktop/README.md)."
    echo "# Written by install.sh once; edit freely. Each service is a plain command."
    echo "log_dir = $(q "$state/cachivache/logs")"
    echo "keep_transcripts = false  # true writes what you said into client.log"
    echo
    echo "[services.whisper]"
    echo "port = $wport"
    echo "command = $(list "$wserver" --host 127.0.0.1 --port "$wport" --inference-path /v1/audio/transcriptions -l auto -t 8 -m "$wmodel")"
    echo
    echo "[services.brain]"
    echo "port = $port"
    echo "cwd = $(q "$checkout")"
    echo "command = $(list "${brain[@]}")"
    echo "env = { FREEFALL_WHISPER_LOCAL_BASE_URL = $(q "http://127.0.0.1:$wport/v1") }"
    echo
    echo "[services.client]"
    echo "command = $(list "$checkout/clients/target/release/freefall-linux" --push-to-talk --brain "ws://127.0.0.1:$port/v1/session" --mode "$mode" --seconds 30)"
    echo "# --mode dry-run plans without acting; background acts (volume, apps, Bluetooth, Wi-Fi)."
    if [ -x "$checkout/scripts/linux/keys.sh" ]; then
      echo
      echo "[keys]"
      echo "command = $(list "$checkout/scripts/linux/keys.sh")"
    fi
  } > "$cfg.tmp"
  mv "$cfg.tmp" "$cfg"
  say "settings: $cfg"
else
  say "settings kept: $cfg (--force-config rewrites it)"
fi

# 6. Check the settings parse and every program exists.
"$py" -I - "$app_dir" "$cfg" <<'PY'
import os, sys
sys.path.insert(0, sys.argv[1])
from pathlib import Path
from cachivache_desktop.config import load
cfg = load(Path(sys.argv[2]))
missing = [s.command[0] for s in cfg.services if not os.access(s.command[0], os.X_OK)]
for m in missing:
    print(f"warning: {m} is missing or not executable (build it before starting Cachivache)")
print("services:", ", ".join(s.name for s in cfg.services))
PY
say "Done. Open Cachivache from the app grid or the desktop."
