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

saved=(); skipped=()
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
    say "Could not save $name in the keyring. Is the keyring unlocked?"
  fi
  unset key
done
say "Saved: ${saved[*]:-nothing}. Kept as they were: ${skipped[*]:-nothing}.\nRestart Cachivache to use new keys."
