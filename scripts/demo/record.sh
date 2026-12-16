#!/usr/bin/env bash
# Run at the repo root in an offline Debian 13 test VM. See README.md here.
set -euo pipefail
umask 077
home=$(mktemp -d /tmp/cachivache-demo.XXXXXXXX)
trap 'rm -rf -- "$home"' EXIT
mkdir -p "$home"/{run,.config,.cache,.local/share/applications,firefox}
env -i HOME="$home" USER="$(id -un)" PATH="$PATH" LANG=C.UTF-8 \
    XDG_RUNTIME_DIR="$home/run" XDG_CONFIG_HOME="$home/.config" \
    XDG_CACHE_HOME="$home/.cache" XDG_DATA_HOME="$home/.local/share" \
    XDG_SESSION_TYPE=x11 XDG_CURRENT_DESKTOP=GNOME LIBGL_ALWAYS_SOFTWARE=1 \
    xvfb-run -a -s '-screen 0 1440x900x24 -nolisten tcp' \
    dbus-run-session -- bash -euo pipefail <<'SESSION'
export DBUS_SYSTEM_BUS_ADDRESS="$DBUS_SESSION_BUS_ADDRESS"
trap 'kill $(jobs -pr) 2>/dev/null || true' EXIT
gsettings set org.gnome.desktop.session idle-delay 0
gsettings set org.gnome.shell welcome-dialog-last-shown-version "$(gnome-shell --version | awk '{print $NF}')"
gsettings set org.gnome.mutter center-new-windows true
gsettings set org.gnome.desktop.background picture-uri "file:///usr/share/backgrounds/gnome/adwaita-l.jpg"
pipewire >"$HOME/pw.log" 2>&1 &
sleep .5
wireplumber >"$HOME/wp.log" 2>&1 &
pipewire-pulse >"$HOME/pulse.log" 2>&1 &
gnome-shell --x11 --sm-disable --force-animations >"$HOME/shell.log" 2>&1 &
shell=$!
FREEFALL_FAKE_TTFT_MS=4000 .venv/bin/freefall serve --port 18766 \
    --provider fake:demo --decider fake --stt fake:search &
brain=$!
sleep 5
kill -0 "$shell" "$brain"
test -S "$HOME/.freefall/control-18766.sock"
xdotool key Escape
pactl load-module module-null-sink sink_name=studio sink_properties=device.description=Speakers
pactl set-default-sink studio
pacat --playback --raw /dev/zero &
# Background mode needs an existing Private target. Keep both on workspace 0.
# Firefox's native file chooser supplies a redrawable window for Private capture.
cat > "$HOME/firefox/user.js" <<'PREFS'
user_pref("browser.shell.checkDefaultBrowser", false);
user_pref("browser.startup.homepage_override.mstone", "ignore");
user_pref("browser.aboutwelcome.enabled", false);
user_pref("browser.toolbars.bookmarks.visibility", "never");
user_pref("browser.newtabpage.activity-stream.feeds.topsites", false);
user_pref("browser.newtabpage.activity-stream.feeds.section.topstories", false);
user_pref("browser.newtabpage.activity-stream.feeds.section.highlights", false);
user_pref("browser.newtabpage.activity-stream.showWeather", false);
user_pref("datareporting.policy.dataSubmissionEnabled", false);
user_pref("datareporting.policy.dataSubmissionPolicyBypassNotification", true);
user_pref("browser.tabs.inTitlebar", 1);
PREFS
cat > "$XDG_DATA_HOME/applications/firefox-esr.desktop" <<EOF
[Desktop Entry]
Name=Firefox
Type=Application
Icon=firefox-esr
Exec=$(command -v firefox-esr) --profile $HOME/firefox --offline --new-window about:home
StartupWMClass=firefox-esr
EOF
firefox-esr --profile "$HOME/firefox" --class Firefox --offline --width 980 --height 570 about:home >"$HOME/firefox.log" 2>&1 &
timeout 15 xdotool search --sync --onlyvisible --class '^Firefox$'
sleep 2
xdotool key ctrl+o
timeout 8 xdotool search --sync --onlyvisible --name 'Open File'
/usr/bin/python3 clients/linux/fixtures/gtk_fixture.py "$HOME/fixture" --name demo-volume &
sleep 1
xdotool set_desktop 1
xdotool mousemove 10 880
sleep 1
.venv/bin/python scripts/demo/capture.py
SESSION
