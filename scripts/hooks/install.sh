#!/usr/bin/env bash
# Turns on the secret scan (scan-secrets.sh) for this clone and all its
# worktrees. Run by `make hooks` and scripts/agents/new-worktree.sh.
#
# It adds two small hooks, pre-commit and pre-push, to this clone's own hooks
# folder (.git/hooks of the main checkout, which every worktree shares). It
# changes no git setting and touches no other hook, so checks a clone already
# has keep running. Safe to run again.
#
# It writes nowhere else. It stops, changes nothing and says what to add when
#   - core.hooksPath is set (in this clone or in the user's git config): that
#     folder may be shared with other projects, or be a path inside each
#     worktree, so it is not ours to write to;
#   - a different pre-commit or pre-push is already there.
set -euo pipefail

marker="cachivache-secret-scan"
cd "$(dirname "${BASH_SOURCE[0]}")"
guidance() { # hook name
  echo "  \"\$(git rev-parse --show-toplevel)/scripts/hooks/scan-secrets.sh\" $1 \"\$@\" || exit 1" >&2
}

if custom=$(git config --get core.hooksPath) && [ -n "$custom" ]; then
  echo "hooks: core.hooksPath is set to '$custom'. Nothing was changed, and the" >&2
  echo "secret scan is NOT on. That folder is yours: add these lines to its hooks." >&2
  echo "In pre-commit:" >&2
  guidance pre-commit
  echo "In pre-push:" >&2
  guidance pre-push
  exit 1
fi

hooks_dir=$(git rev-parse --path-format=absolute --git-common-dir)/hooks
mkdir -p "$hooks_dir"

for name in pre-commit pre-push; do
  hook="$hooks_dir/$name"
  if [ -e "$hook" ] && ! grep -q "$marker" "$hook"; then
    echo "hooks: $hook already exists and is not ours. Nothing was changed." >&2
    echo "The secret scan is NOT on. Add this line to it, or move it away and run this again:" >&2
    guidance "$name"
    exit 1
  fi
done

for name in pre-commit pre-push; do
  cat >"$hooks_dir/$name" <<EOF
#!/bin/sh
# $marker: written by scripts/hooks/install.sh. Runs the scan of the worktree
# the commit or push is made from.
scan="\$(git rev-parse --show-toplevel)/scripts/hooks/scan-secrets.sh"
if [ ! -x "\$scan" ]; then
  echo "secret scan: this branch is older than the scan (no scripts/hooks). Skipped." >&2
  exit 0
fi
exec "\$scan" $name "\$@"
EOF
  chmod +x "$hooks_dir/$name"
done
echo "hooks: commits and pushes in this clone are now scanned for keys ($hooks_dir)"
