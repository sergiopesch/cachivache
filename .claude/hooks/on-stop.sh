#!/bin/bash
# .claude/hooks/on-stop.sh
# Runs when a Claude Code session wants to stop. In a cloud session it runs
# scripts/check.sh and sends Claude back while the checks fail (three tries).
# Exit 0 lets Claude stop, exit 2 sends it back with what is on stderr.

# Only in a cloud session: hooks run outside the sandbox, and on the ThinkPad
# the tests would run as Sergio while he may be using it.
[ "$CLAUDE_CODE_REMOTE" = "true" ] || exit 0
cd "$CLAUDE_PROJECT_DIR" || exit 2

# Nothing to check when the session changed nothing: a clean tree with no
# commit that main does not already have.
if [ -z "$(git status --porcelain 2>/dev/null)" ] &&
  git merge-base --is-ancestor HEAD origin/main 2>/dev/null; then
  exit 0
fi

# The same tree already passed, so do not spend three minutes on it again.
state=$( (git rev-parse HEAD; git status --porcelain; git diff HEAD) 2>/dev/null | sha256sum | cut -d' ' -f1)
if [ -f /tmp/check.passed ] && [ "$(cat /tmp/check.passed)" = "$state" ]; then
  exit 0
fi

# The checks pass, so Claude can stop
if bash scripts/check.sh > /tmp/check.log 2>&1 < /dev/null; then
  rm -f /tmp/check.tries
  echo "$state" > /tmp/check.passed
  exit 0
fi

# Still failing after three tries, so let Claude stop
echo try >> /tmp/check.tries
if [ "$(wc -l < /tmp/check.tries)" -gt 3 ]; then
  rm -f /tmp/check.tries
  echo '{"systemMessage": "scripts/check.sh is still failing after three tries"}'
  exit 0
fi

# Show Claude what failed, and send it back
echo "scripts/check.sh failed:" >&2
tail -n 80 /tmp/check.log | tail -c 8000 >&2
echo "If a check is wrong or you can't reach something, don't work around it. Say what's blocking you." >&2
echo "Checks failed"
exit 2
