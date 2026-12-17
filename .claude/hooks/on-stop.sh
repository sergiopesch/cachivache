#!/bin/bash
# .claude/hooks/on-stop.sh
# Runs when a Claude Code session wants to stop. In a cloud session it runs
# scripts/check.sh and sends Claude back while the checks fail (three tries).
# Exit 0 lets Claude stop, exit 2 sends it back with what is on stderr.

# Only in a cloud session: hooks run outside the sandbox, and on the ThinkPad
# the tests would run as Sergio while he may be using it.
[ "$CLAUDE_CODE_REMOTE" = "true" ] || exit 0
cd "$CLAUDE_PROJECT_DIR" || exit 2

# One set of files per session and worktree, so a new session gets its own three
# tries and two worktrees do not share them. The session id is in the hook's input.
session=$(python3 -c 'import json,sys; print(json.load(sys.stdin).get("session_id",""))' 2>/dev/null)
key=$(printf '%s\n%s' "$CLAUDE_PROJECT_DIR" "$session" | sha256sum | cut -c1-16)
log=/tmp/check.$key.log tries=/tmp/check.$key.tries passed=/tmp/check.$key.passed

# Nothing to check when the session changed nothing: a clean tree with no
# commit that main does not already have.
if [ -z "$(git status --porcelain 2>/dev/null)" ] &&
  git merge-base --is-ancestor HEAD origin/main 2>/dev/null; then
  exit 0
fi

# The same tree already passed, so do not spend three minutes on it again. With
# untracked files there is no cheap, safe way to know they are unchanged (git diff
# does not show them, and they may be links or pipes), so then the checks run.
state=""
if [ -z "$(git ls-files --others --exclude-standard | head -n 1)" ]; then
  state=$( (git rev-parse HEAD; git status --porcelain; git diff HEAD) 2>/dev/null | sha256sum | cut -d' ' -f1)
  if [ -f "$passed" ] && [ "$(cat "$passed")" = "$state" ]; then
    exit 0
  fi
fi

# The checks pass, so Claude can stop
if bash scripts/check.sh > "$log" 2>&1 < /dev/null; then
  rm -f "$tries"
  if [ -n "$state" ]; then echo "$state" > "$passed"; else rm -f "$passed"; fi
  exit 0
fi

# Still failing after three tries, so let Claude stop
echo try >> "$tries"
if [ "$(wc -l < "$tries")" -gt 3 ]; then
  rm -f "$tries"
  echo '{"systemMessage": "scripts/check.sh is still failing after three tries"}'
  exit 0
fi

# Show Claude what failed, and send it back
echo "scripts/check.sh failed:" >&2
tail -n 80 "$log" | tail -c 8000 >&2
echo "If a check is wrong or you can't reach something, don't work around it. Say what's blocking you." >&2
echo "Checks failed"
exit 2
