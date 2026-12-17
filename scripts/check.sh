#!/usr/bin/env bash
# The fast checks an agent runs before it calls work done: lint and formatting,
# then every Python test (the protocol schema test is one of them). It calls the
# same make targets as CI, so a pass here means those CI jobs pass too.
#
# Left for CI because they are slow or need system packages: Rust clippy and the
# client tests (rust-ubuntu), the real Linux backends and the desktop app
# (linux-e2e), and the security jobs (gitleaks, audit, workflows, leak-scan).
# If you changed Rust, also run `make test-linux`.
#
# Runs on Ubuntu from a fresh clone, in cloud sessions and on your own machine.
# Runs every check, lists what failed, and exits 1 if anything did.
set -uo pipefail
cd "$(dirname "$0")/.."

failed=()
run() { # name, command...
  local name=$1
  shift
  echo "== $name"
  "$@" || failed+=("$name")
}

# tests/test_app_notes.py runs the CLI under a Latin-1 locale. CI creates it the
# same way. Only as root in a cloud session or CI: on the ThinkPad nothing
# system-wide changes without Sergio's yes (AGENTS.md), so there the test says
# what is missing instead.
if [ "$(id -u)" = 0 ] && { [ "${CLAUDE_CODE_REMOTE:-}" = true ] || [ "${CI:-}" = true ]; } && ! locale -a 2>/dev/null | grep -qi '^en_US\.iso88591$'; then
  localedef -i en_US -f ISO-8859-1 en_US.ISO8859-1 || true
fi

run "lint (ruff, ruff format, cargo fmt)" make --no-print-directory ci-lint
run "python tests" make --no-print-directory ci-python

if [ ${#failed[@]} -gt 0 ]; then
  echo
  echo "scripts/check.sh: FAILED"
  printf '  - %s\n' "${failed[@]}"
  exit 1
fi
echo
echo "scripts/check.sh: PASS (Rust, linux-e2e and the security jobs run in CI)"
