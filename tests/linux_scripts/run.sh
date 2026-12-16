#!/usr/bin/env bash
# Offline checks for scripts/linux/{keys.sh,with-keys.sh} with a stand-in
# keyring (CACHIVACHE_SYSTEM_PYTHON). Never touches a real keyring.
set -uo pipefail
S="$(cd "$(dirname "$0")/../../scripts/linux" && pwd)"
T="$(mktemp -d)"; trap 'rm -rf "$T"' EXIT
fail=0; check() { if eval "$2"; then echo "ok   $1"; else echo "FAIL $1"; fail=1; fi; }

cat > "$T/ok" <<'P'
#!/bin/bash
case "$3" in lookup) printf 'SYNTH-%s' "$4";; has) exit 1;; store) cat >/dev/null;; esac
P
cat > "$T/reject" <<'P'
#!/bin/bash
case "$3" in has) exit 1;; store) cat >/dev/null; exit 1;; esac
P
chmod +x "$T/ok" "$T/reject"
run_keys() { env -u DISPLAY -u WAYLAND_DISPLAY CACHIVACHE_KEYS_STDIN=1 CACHIVACHE_SYSTEM_PYTHON="$T/$1" bash "$S/keys.sh" <<<"$2"; }

out="$(run_keys ok $'k1\nk2')"; rc=$?
check "saves both, exit 0" '[ $rc -eq 0 ] && grep -q "Saved: OPENAI_API_KEY BRAVE_SEARCH_API_KEY" <<<"$out"'
check "asks to restart after a save" 'grep -q Restart <<<"$out"'
check "never shows the key" '! grep -q k1 <<<"$out"'
out="$(run_keys reject $'k1\nk2')"; rc=$?
check "failed stores exit non-zero" '[ $rc -ne 0 ] && grep -q "Could NOT save: OPENAI_API_KEY BRAVE_SEARCH_API_KEY" <<<"$out"'
check "no restart advice when nothing changed" '! grep -q Restart <<<"$out"'
out="$(run_keys ok $'\n\n')"; rc=$?
check "empty answers keep keys, exit 0, no restart" '[ $rc -eq 0 ] && ! grep -q Restart <<<"$out"'

w() { env -i PATH="$PATH" CACHIVACHE_SYSTEM_PYTHON="$T/ok" "$@" bash "$S/with-keys.sh" env 2>/dev/null; }
check "loads saved keys" 'w | grep -q "^OPENAI_API_KEY=SYNTH-OPENAI_API_KEY$"'
for pair in OPENAI_API_KEY:OPENAI_API_KEY GEMINI_API_KEY:GOOGLE_API_KEY ANTHROPIC_API_KEY:CLAUDE_API_KEY BRAVE_SEARCH_API_KEY:BRAVE_API_KEY OPENROUTER_API_KEY:OPENROUTER_API_KEY; do
  saved="${pair%%:*}"; alias="${pair#*:}"
  check "$alias set wins over saved $saved" "! w $alias=mine | grep -q '^$saved=SYNTH'"
done
check "CACHIVACHE_NO_KEYRING reads nothing" '! w CACHIVACHE_NO_KEYRING=1 | grep -q SYNTH'
out="$(env -u DISPLAY -u WAYLAND_DISPLAY CACHIVACHE_SYSTEM_PYTHON="$T/ok" bash "$S/keys.sh" </dev/null 2>&1)"; rc=$?
check "no window and no terminal fails visibly" '[ $rc -ne 0 ] && grep -q zenity <<<"$out"'
tr="$(env -i PATH="$PATH" CACHIVACHE_SYSTEM_PYTHON="$T/ok" bash -x "$S/with-keys.sh" true 2>&1)"
check "bash -x shows no key" '! grep -q SYNTH <<<"$tr"'
exit $fail
