#!/usr/bin/env bash
# Turns on the secret scan (scan-secrets.sh) for this clone and all its
# worktrees. Run by `make hooks` and scripts/agents/new-worktree.sh.
#
# It adds two small hooks, pre-commit and pre-push, to the folder git already
# reads hooks from (.git/hooks, or wherever core.hooksPath points). It changes
# no git setting and touches no other hook, so checks a clone already has keep
# running. Safe to run again. If a different pre-commit or pre-push is already
# there it stops and says what to add, without changing anything.
set -euo pipefail

marker="cachivache-secret-scan"
cd "$(dirname "${BASH_SOURCE[0]}")"
hooks_dir=$(git rev-parse --path-format=absolute --git-path hooks)
mkdir -p "$hooks_dir"

for name in pre-commit pre-push; do
  hook="$hooks_dir/$name"
  if [ -e "$hook" ] && ! grep -q "$marker" "$hook"; then
    echo "hooks: $hook already exists and is not ours. Nothing was changed." >&2
    echo "Add this line to it, or move it away and run this again:" >&2
    echo "  \"\$(git rev-parse --show-toplevel)/scripts/hooks/scan-secrets.sh\" $name \"\$@\" || exit 1" >&2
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
