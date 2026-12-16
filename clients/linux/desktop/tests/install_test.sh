#!/usr/bin/env bash
# install.sh in a throwaway HOME: it keeps files it did not write (a sibling
# icon, an earlier app entry and desktop launcher), and --uninstall removes
# only its own files and puts the earlier ones back.
set -euo pipefail
here=$(cd "$(dirname "$0")/.." && pwd)
home=$(mktemp -d)
trap 'rm -rf "$home"' EXIT
export HOME=$home XDG_DATA_HOME=$home/.local/share XDG_CONFIG_HOME=$home/.config XDG_STATE_HOME=$home/.local/state
APP_ID=io.github.sergiopesch.Cachivache
apps=$XDG_DATA_HOME/applications
icons=$XDG_DATA_HOME/icons/hicolor
mkdir -p "$apps" "$icons/scalable/apps" "$home/Desktop"
printf '[Desktop Entry]\nName=Cachivache\nExec=/old/talk.sh\nNoDisplay=true\n' > "$apps/$APP_ID.desktop"
printf '[Desktop Entry]\nName=Mine\n' > "$home/Desktop/$APP_ID.desktop"
echo '<svg/>' > "$icons/scalable/apps/$APP_ID-Notes.svg"
fail() { echo "install test: FAILED: $*" >&2; exit 1; }

"$here/install.sh" >/dev/null
"$here/install.sh" >/dev/null # a second run must not back up its own files
grep -q '^X-Cachivache-App=true' "$apps/$APP_ID.desktop" || fail "app entry not written"
grep -q 'Exec=/old/talk.sh' "$apps/$APP_ID.desktop.before-app" || fail "earlier entry not kept"
grep -q 'Name=Mine' "$home/Desktop/$APP_ID.desktop.before-app" || fail "earlier desktop launcher not kept"
[ -f "$icons/scalable/status/$APP_ID-idle-symbolic.svg" ] || fail "tray icon not installed"
[ -f "$XDG_CONFIG_HOME/cachivache/app.toml" ] || fail "settings not written"
for f in $(cat "$XDG_DATA_HOME/cachivache/installed.txt"); do
  case "$f" in "$HOME"/*) ;; *) fail "manifest names a file outside HOME: $f" ;; esac
done

"$here/install.sh" --uninstall >/dev/null
[ -f "$icons/scalable/apps/$APP_ID-Notes.svg" ] || fail "uninstall removed a sibling icon it did not write"
[ ! -e "$icons/scalable/status/$APP_ID-idle-symbolic.svg" ] || fail "uninstall left its own icon"
grep -q 'Exec=/old/talk.sh' "$apps/$APP_ID.desktop" || fail "earlier app entry not restored"
grep -q 'Name=Mine' "$home/Desktop/$APP_ID.desktop" || fail "earlier desktop launcher not restored"
[ ! -e "$apps/$APP_ID.desktop.before-app" ] || fail "backup left behind"
[ ! -d "$XDG_DATA_HOME/cachivache/app" ] || fail "app folder left behind"
[ -f "$XDG_CONFIG_HOME/cachivache/app.toml" ] || fail "uninstall removed settings"
echo "install test: OK"
