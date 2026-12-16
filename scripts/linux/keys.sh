#!/usr/bin/env bash
# Enter Cachivache's API keys once. Opens a small window per key (zenity),
# or asks in the terminal when there is no window. Keys go straight into the
# desktop keyring (GNOME Keyring), never into a file, the screen or a log.
set +x  # never trace: a traced assignment would print a key
set -uo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"
PY="${CACHIVACHE_SYSTEM_PYTHON:-/usr/bin/python3}"
KEYS=("OPENAI_API_KEY|OpenAI API key (sk-...) for understanding free-form requests"
      "BRAVE_SEARCH_API_KEY|Brave Search API key for web and image search")
gui() { [ -n "${DISPLAY:-}${WAYLAND_DISPLAY:-}" ] && command -v zenity >/dev/null; }
say() { if gui; then zenity --info --title=Cachivache --text="$1" 2>/dev/null; else echo "$1"; fi; }

if [ -n "${CACHIVACHE_NO_KEYRING:-}" ]; then
  echo "CACHIVACHE_NO_KEYRING is set: this window would touch the keyring, so it does nothing" >&2
  exit 2
fi
if ! gui && [ ! -t 0 ] && [ -z "${CACHIVACHE_KEYS_STDIN:-}" ]; then
  # Started from the app grid with no window toolkit: say so, do not pretend.
  # (CACHIVACHE_KEYS_STDIN=1 lets tests pipe answers in.)
  command -v notify-send >/dev/null && notify-send "Cachivache keys" "zenity is needed to show the key window."
  echo "zenity is needed to show the key window (or run this in a terminal)" >&2
  exit 1
fi
saved=(); skipped=(); failed=()
for entry in "${KEYS[@]}"; do
  name="${entry%%|*}"; what="${entry#*|}"
  status="not saved yet"
  "$PY" -I "$HERE/secret.py" has "$name" 2>/dev/null && status="already saved (leave empty to keep it)"
  if gui; then
    key="$(zenity --entry --hide-text --title="Cachivache keys" \
      --text="$what\n$status\n\nPaste it here:" 2>/dev/null)" || { skipped+=("$name"); continue; }
  else
    printf '%s (%s)\nPaste it and press Enter (nothing is shown): ' "$what" "$status"
    IFS= read -rs key || key=""; echo
  fi
  if [ -z "${key// /}" ]; then skipped+=("$name"); unset key; continue; fi
  if printf '%s' "$key" | "$PY" -I "$HERE/secret.py" store "$name"; then
    saved+=("$name")
  else
    failed+=("$name")
  fi
  unset key
done
msg="Saved: ${saved[*]:-nothing}. Kept as they were: ${skipped[*]:-nothing}."
[ ${#failed[@]} -gt 0 ] && msg="$msg\nCould NOT save: ${failed[*]} (is the keyring unlocked?)."
[ ${#saved[@]} -gt 0 ] && msg="$msg\nRestart Cachivache's brain (it loads keys when it starts, through with-keys.sh) to use the new keys."
say "$msg"
[ ${#failed[@]} -eq 0 ]
