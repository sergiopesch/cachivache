#!/usr/bin/env bash
# Create an isolated git worktree for one agent and one task.
# Usage: scripts/agents/new-worktree.sh <agent> <topic>
# Result: <base>/worktrees/<agent>-<topic> on branch agent/<agent>/<topic>, from origin/main,
# where <base> is the folder that holds the main checkout (see project/LOCAL-LAYOUT.md).
set -euo pipefail

if [ "$#" -ne 2 ]; then
  echo "usage: $0 <agent> <topic>   e.g. $0 claude bluetooth-tools" >&2
  exit 2
fi

slug() { printf '%s' "$1" | tr '[:upper:]' '[:lower:]' | tr -c 'a-z0-9-' '-' | sed 's/-\{2,\}/-/g; s/^-//; s/-$//'; }
agent=$(slug "$1")
topic=$(slug "$2")
if [ -z "$agent" ] || [ -z "$topic" ]; then
  echo "agent and topic must contain letters or digits" >&2
  exit 2
fi

# The main checkout, found from this script's own location, so it works from any directory
# and from inside a worktree.
script_dir=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
if ! common=$(cd "$script_dir" && git rev-parse --git-common-dir 2>/dev/null) || [ -z "$common" ]; then
  echo "run this script from inside the repo checkout: $script_dir is not in a git repository" >&2
  exit 2
fi
root=$(dirname "$(cd "$script_dir" && cd "$common" && pwd)")
base=$(dirname "$root")
branch="agent/${agent}/${topic}"
dest="$base/worktrees/${agent}-${topic}"
mkdir -p "$base/worktrees" "$base/artifacts/${agent}"

if [ -e "$dest" ]; then
  echo "already exists: $dest" >&2
  exit 1
fi

git -C "$root" fetch --quiet origin main
git -C "$root" worktree add -b "$branch" "$dest" origin/main
# Scan every commit and push for keys before it reaches GitHub (the repo is public).
# One setting covers the checkout and all its worktrees; each uses its own scripts/hooks.
git -C "$root" config core.hooksPath scripts/hooks
echo
echo "Worktree: $dest"
echo "Branch:   $branch"
echo "Artifacts: $base/artifacts/${agent}/"
echo "Remove when merged: git worktree remove \"$dest\" && git branch -d \"$branch\""
