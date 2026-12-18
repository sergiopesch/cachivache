#!/usr/bin/env bash
# Run a command with Cachivache's API keys from the desktop keyring in its
# environment, e.g. `with-keys.sh freefall serve ...`. A key already set in
# the environment wins (CI, or a one-off override). Keys are never printed;
# only the names that were loaded go to stderr.
set +x  # never trace: a traced assignment would print a key
set -euo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"
PY="${CACHIVACHE_SYSTEM_PYTHON:-/usr/bin/python3}"
loaded=()
# Agents testing on the shared machine: CACHIVACHE_NO_KEYRING=1 reads nothing
# from the keyring, so only keys from your own environment are used.
if [ -n "${CACHIVACHE_NO_KEYRING:-}" ]; then
  echo "keys: keyring skipped (CACHIVACHE_NO_KEYRING)" >&2
  exec "$@"
fi
# One line per provider: the name the key is saved under, then the other
# names the brain also reads for it (src/freefall/config.py). If any of them
# is already set, the caller chose a key and the saved one is not loaded.
PROVIDERS=("OPENAI_API_KEY"
           "BRAVE_SEARCH_API_KEY BRAVE_API_KEY"
           "SPOTIFY_CLIENT_ID"
           "SPOTIFY_REFRESH_TOKEN"
           "CHANNEL3_API_KEY"
           "FASHN_API_KEY"
           "ANTHROPIC_API_KEY CLAUDE_API_KEY"
           "GEMINI_API_KEY GOOGLE_API_KEY"
           "OPENROUTER_API_KEY"
           "TYPESAFE_API_KEY")
failed=()
# Error text from secret.py; if no temp file can be made, start anyway
# without the reason.
errf="$(mktemp 2>/dev/null)" || errf=""
for names in "${PROVIDERS[@]}"; do
  name="${names%% *}"
  set_already=""
  for alias in $names; do [ -n "${!alias:-}" ] && set_already=1; done
  [ -n "$set_already" ] && continue
  rc=0
  value="$("$PY" -I "$HERE/secret.py" lookup "$name" 2>"${errf:-/dev/null}")" || rc=$?
  if [ $rc -eq 0 ] && [ -n "$value" ]; then
    export "$name=$value"
    loaded+=("$name")
  elif [ $rc -ne 1 ]; then
    # Not "no such key": the keyring could not be read. secret.py's
    # messages never contain a key.
    reason="unknown reason"
    [ -n "$errf" ] && reason="$(head -c 200 "$errf" | tr '\n' ' ')"
    failed+=("$name ($reason)")
  fi
  unset value
done
[ -n "$errf" ] && rm -f "$errf"
echo "keys: ${loaded[*]:-none} from the keyring" >&2
# Spotify may replace the refresh token when the brain refreshes it (the old
# one then stops working): the brain saves the new one with this helper.
export CACHIVACHE_SECRET_HELPER="$HERE/secret.py"
for f in "${failed[@]}"; do echo "keys: could not read $f" >&2; done
exec "$@"
