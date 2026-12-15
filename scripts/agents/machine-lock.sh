#!/usr/bin/env bash
# Take turns on the shared test machine (Sergio's ThinkPad).
# One agent tests on it at a time. The lock is a directory, so taking it is atomic.
#
#   scripts/agents/machine-lock.sh take <agent> <branch> "<what you will test>"
#   scripts/agents/machine-lock.sh status
#   scripts/agents/machine-lock.sh release <agent>
#
# A lock older than 2 hours is reported as stale. Never break someone else's lock:
# ask Sergio.
set -euo pipefail

# The lock lives in <base>/.machine.lock, next to repo/ and worktrees/ (project/LOCAL-LAYOUT.md),
# so every agent on this machine sees the same one.
script_dir=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
if ! common=$(cd "$script_dir" && git rev-parse --git-common-dir 2>/dev/null) || [ -z "$common" ]; then
  if [ -z "${CACHIVACHE_LOCK_DIR:-}" ]; then
    echo "run this script from inside the repo checkout (or set CACHIVACHE_LOCK_DIR)" >&2
    exit 2
  fi
else
  base=$(dirname "$(dirname "$(cd "$script_dir" && cd "$common" && pwd)")")
fi
dir="${CACHIVACHE_LOCK_DIR:-${base:-}/.machine.lock}"
info="$dir/info"
stale_after=$((2 * 60 * 60))

show() {
  if [ ! -d "$dir" ]; then
    echo "free"
    return 0
  fi
  cat "$info" 2>/dev/null || echo "held (no info file)"
  local since now
  since=$(sed -n 's/^since_epoch=//p' "$info" 2>/dev/null || echo 0)
  now=$(date +%s)
  if [ -n "$since" ] && [ $((now - since)) -gt "$stale_after" ]; then
    echo "STALE: held for more than 2 hours. Ask Sergio before doing anything."
  fi
}

case "${1:-}" in
  take)
    [ "$#" -eq 4 ] || { echo "usage: $0 take <agent> <branch> \"<purpose>\"" >&2; exit 2; }
    if mkdir "$dir" 2>/dev/null; then
      {
        echo "agent=$2"
        echo "branch=$3"
        echo "purpose=$4"
        echo "since=$(date -Is)"
        echo "since_epoch=$(date +%s)"
      } > "$info"
      echo "taken by $2"
    else
      echo "busy:" >&2
      show >&2
      exit 1
    fi
    ;;
  release)
    [ "$#" -eq 2 ] || { echo "usage: $0 release <agent>" >&2; exit 2; }
    if [ ! -d "$dir" ]; then
      echo "already free"
      exit 0
    fi
    holder=$(sed -n 's/^agent=//p' "$info" 2>/dev/null || true)
    if [ "$holder" != "$2" ]; then
      echo "held by '$holder', not '$2': not releasing" >&2
      exit 1
    fi
    rm -f "$info" && rmdir "$dir"
    echo "released"
    ;;
  status)
    show
    ;;
  *)
    echo "usage: $0 take|status|release ..." >&2
    exit 2
    ;;
esac
