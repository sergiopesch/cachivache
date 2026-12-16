#!/usr/bin/env bash
# Run a command with Cachivache's API keys from the desktop keyring in its
# environment, e.g. `with-keys.sh freefall serve ...`. A key already set in
# the environment wins (CI, or a one-off override). Keys are never printed;
# only the names that were loaded go to stderr.
set -euo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"
PY="${CACHIVACHE_SYSTEM_PYTHON:-/usr/bin/python3}"
loaded=()
for name in OPENAI_API_KEY BRAVE_SEARCH_API_KEY ANTHROPIC_API_KEY GEMINI_API_KEY OPENROUTER_API_KEY; do
  [ -n "${!name:-}" ] && continue
  if value="$("$PY" -I "$HERE/secret.py" lookup "$name" 2>/dev/null)" && [ -n "$value" ]; then
    export "$name=$value"
    loaded+=("$name")
  fi
  unset value
done
echo "keys: ${loaded[*]:-none} from the keyring" >&2
exec "$@"
