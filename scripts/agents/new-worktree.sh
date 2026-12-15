#!/usr/bin/env bash
# Create an isolated git worktree for one agent and one task.
# Usage: scripts/agents/new-worktree.sh <agent> <topic>
# Result: ../cachivache-worktrees/<agent>-<topic> on branch agent/<agent>/<topic>, from origin/main.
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

root=$(git rev-parse --show-toplevel)
branch="agent/${agent}/${topic}"
dest="$(dirname "$root")/cachivache-worktrees/${agent}-${topic}"

if [ -e "$dest" ]; then
  echo "already exists: $dest" >&2
  exit 1
fi

git -C "$root" fetch --quiet origin main
git -C "$root" worktree add -b "$branch" "$dest" origin/main
echo
echo "Worktree: $dest"
echo "Branch:   $branch"
echo "Remove when merged: git worktree remove \"$dest\" && git branch -d \"$branch\""
