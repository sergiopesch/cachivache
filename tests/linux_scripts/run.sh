#!/usr/bin/env bash
# Offline checks for scripts/linux/{keys.sh,with-keys.sh} with a stand-in
# keyring (CACHIVACHE_SYSTEM_PYTHON). Never touches a real keyring.
set -uo pipefail
S="$(cd "$(dirname "$0")/../../scripts/linux" && pwd)"
T="$(mktemp -d)"; trap 'rm -rf "$T"' EXIT
fail=0; check() { if eval "$2"; then echo "ok   $1"; else echo "FAIL $1"; fail=1; fi; }

cat > "$T/ok" <<'P'
#!/bin/bash
echo "$3 $4" >> "${CALLS:-/dev/null}"
case "$3" in lookup) printf 'SYNTH-%s' "$4";; has) exit 1;; store) cat >/dev/null;; esac
P
cat > "$T/reject" <<'P'
#!/bin/bash
case "$3" in has) exit 1;; store) cat >/dev/null; exit 1;; esac
P
chmod +x "$T/ok" "$T/reject"
# The session's own CACHIVACHE_NO_KEYRING guard is lifted only for these
# stand-in runs, which never reach a real keyring.
run_keys() { env -u DISPLAY -u WAYLAND_DISPLAY -u CACHIVACHE_NO_KEYRING CACHIVACHE_KEYS_STDIN=1 CACHIVACHE_SYSTEM_PYTHON="$T/$1" bash "$S/keys.sh" <<<"$2"; }

out="$(run_keys ok $'k1\nk2')"; rc=$?
check "saves both, exit 0" '[ $rc -eq 0 ] && grep -q "Saved: OPENAI_API_KEY BRAVE_SEARCH_API_KEY" <<<"$out"'
check "asks to restart after a save" 'grep -q Restart <<<"$out"'
check "never shows the key" '! grep -q k1 <<<"$out"'
out="$(run_keys reject $'k1\nk2')"; rc=$?
check "failed stores exit non-zero" '[ $rc -ne 0 ] && grep -q "Could NOT save: OPENAI_API_KEY BRAVE_SEARCH_API_KEY" <<<"$out"'
check "no restart advice when nothing changed" '! grep -q Restart <<<"$out"'
out="$(run_keys ok $'\n\n')"; rc=$?
check "empty answers keep keys, exit 0, no restart" '[ $rc -eq 0 ] && ! grep -q Restart <<<"$out"'

# Keep the existing prompts untouched and save only the new field.
out="$(CALLS="$T/spotify" run_keys ok $'\n\nexample-id' 2>&1)"; rc=$?
check "saves only the Spotify client ID" '[ $rc -eq 0 ] && [ "$(grep "^store " "$T/spotify")" = "store SPOTIFY_CLIENT_ID" ]'
check "keeps the Spotify client ID out of output" '! grep -q example-id <<<"$out"'
out="$(run_keys reject $'\n\nexample-id' 2>&1)"; rc=$?
check "reports Spotify store failure without the value" '[ $rc -ne 0 ] && grep -q "Could NOT save: SPOTIFY_CLIENT_ID" <<<"$out" && ! grep -q example-id <<<"$out"'

# The optional decision-model keys are the sixth and seventh prompts.
out="$(CALLS="$T/extra" run_keys ok $'\n\n\n\n\nor-example\nts-example' 2>&1)"; rc=$?
check "saves only the OpenRouter and TypeSafe keys" '[ $rc -eq 0 ] && [ "$(grep "^store " "$T/extra" | tr "\n" " ")" = "store OPENROUTER_API_KEY store TYPESAFE_API_KEY " ]'
check "keeps those keys out of output" '! grep -q -e or-example -e ts-example <<<"$out"'

w() { env -i PATH="$PATH" CACHIVACHE_SYSTEM_PYTHON="$T/ok" "$@" bash "$S/with-keys.sh" env 2>/dev/null; }
check "loads saved keys" 'w | grep -q "^OPENAI_API_KEY=SYNTH-OPENAI_API_KEY$"'
check "loads the Spotify client ID" 'w | grep -q "^SPOTIFY_CLIENT_ID=SYNTH-SPOTIFY_CLIENT_ID$"'
check "loads the TypeSafe key" 'w | grep -q "^TYPESAFE_API_KEY=SYNTH-TYPESAFE_API_KEY$"'
for pair in SPOTIFY_CLIENT_ID:SPOTIFY_CLIENT_ID OPENAI_API_KEY:OPENAI_API_KEY GEMINI_API_KEY:GOOGLE_API_KEY ANTHROPIC_API_KEY:CLAUDE_API_KEY BRAVE_SEARCH_API_KEY:BRAVE_API_KEY OPENROUTER_API_KEY:OPENROUTER_API_KEY TYPESAFE_API_KEY:TYPESAFE_API_KEY; do
  saved="${pair%%:*}"; alias="${pair#*:}"
  check "$alias set wins over saved $saved" "! w $alias=mine | grep -q '^$saved=SYNTH'"
done
: > "$T/calls"
out="$(env -i PATH="$PATH" CALLS="$T/calls" CACHIVACHE_NO_KEYRING=1 CACHIVACHE_SYSTEM_PYTHON="$T/ok" bash "$S/with-keys.sh" echo RAN 2>/dev/null)"; rc=$?
check "CACHIVACHE_NO_KEYRING never calls the keyring and runs the command" '[ $rc -eq 0 ] && [ "$out" = RAN ] && [ ! -s "$T/calls" ]'
out="$(env -u DISPLAY -u WAYLAND_DISPLAY CALLS="$T/calls" CACHIVACHE_NO_KEYRING=1 CACHIVACHE_KEYS_STDIN=1 CACHIVACHE_SYSTEM_PYTHON="$T/ok" bash "$S/keys.sh" <<<$'k1\nk2' 2>&1)"; rc=$?
check "key window refuses in no-keyring mode without touching the keyring" '[ $rc -eq 2 ] && [ ! -s "$T/calls" ]'
cat > "$T/broken" <<'P'
#!/bin/bash
echo "the keyring library is not available: test" >&2; exit 3
P
chmod +x "$T/broken"
err="$(env -i PATH="$PATH" CACHIVACHE_SYSTEM_PYTHON="$T/broken" bash "$S/with-keys.sh" true 2>&1 >/dev/null)"
check "an unusable keyring is reported, not shown as no keys" 'grep -q "could not read OPENAI_API_KEY (the keyring library is not available" <<<"$err"'
out="$(env -u DISPLAY -u WAYLAND_DISPLAY -u CACHIVACHE_NO_KEYRING CACHIVACHE_SYSTEM_PYTHON="$T/ok" bash "$S/keys.sh" </dev/null 2>&1)"; rc=$?
check "no window and no terminal fails visibly" '[ $rc -ne 0 ] && grep -q zenity <<<"$out"'
tr="$(env -i PATH="$PATH" CACHIVACHE_SYSTEM_PYTHON="$T/ok" bash -x "$S/with-keys.sh" true 2>&1)"
check "bash -x shows no key" '! grep -q SYNTH <<<"$tr"'
out="$(run_keys broken $'\n\n')"
check "an unknown keyring state is not shown as 'not saved yet'" '! grep -q "not saved yet" <<<"$out" && grep -q "could not check the keyring" <<<"$out"'
mkdir -p "$T/bin"
printf '#!/bin/bash\necho "cannot open display" >&2\nexit 255\n' > "$T/bin/zenity"; chmod +x "$T/bin/zenity"
out="$(env -u CACHIVACHE_NO_KEYRING DISPLAY=:99 PATH="$T/bin:$PATH" CACHIVACHE_SYSTEM_PYTHON="$T/ok" bash "$S/keys.sh" </dev/null 2>&1)"; rc=$?
check "a zenity that cannot start fails visibly, not as Cancel" '[ $rc -ne 0 ] && grep -q "could not open" <<<"$out"'
printf '#!/bin/bash\nexit 1\n' > "$T/bin/zenity"
out="$(env -u CACHIVACHE_NO_KEYRING DISPLAY=:99 PATH="$T/bin:$PATH" CACHIVACHE_SYSTEM_PYTHON="$T/ok" bash "$S/keys.sh" </dev/null 2>&1)"; rc=$?
check "Cancel in the window keeps keys, exit 0" '[ $rc -eq 0 ] && grep -q "Kept as they were: OPENAI_API_KEY BRAVE_SEARCH_API_KEY SPOTIFY_CLIENT_ID" <<<"$out"'
out="$(env -i PATH="$PATH" TMPDIR="$T/missing" OPENAI_API_KEY=a BRAVE_API_KEY=b CLAUDE_API_KEY=c GOOGLE_API_KEY=d OPENROUTER_API_KEY=e CACHIVACHE_SYSTEM_PYTHON="$T/ok" bash "$S/with-keys.sh" echo RAN 2>/dev/null)"
check "starts without writable temp space" '[ "$out" = RAN ]'
out="$(env -i PATH="$PATH" TMPDIR="$T/missing" CACHIVACHE_SYSTEM_PYTHON="$T/broken" bash "$S/with-keys.sh" echo RAN 2>&1)"
check "no temp space and a broken keyring still runs and reports" 'grep -q RAN <<<"$out" && grep -q "could not read OPENAI_API_KEY" <<<"$out"'
exit $fail
