#!/usr/bin/env bash
# Opt-in only. Build offline, then give the two streams a private daemon
# with no session manager, devices, desktop sockets or external network.
set -euo pipefail
cd "$(dirname "$0")/../../../.."
fixture=clients/linux/tests/stream_time
test_bin=$(cargo test --offline --locked --manifest-path clients/Cargo.toml \
  -p freefall-linux --features pipewire --test stream_time --no-run --message-format=json |
  python3 -c 'import json, sys
for line in sys.stdin:
    obj = json.loads(line)
    if obj.get("target", {}).get("name") == "stream_time" and obj.get("executable"):
        print(obj["executable"])')
test -x "$test_bin"
mkdir -p .scratch
build=$(mktemp -d .scratch/stream-time.XXXXXXXX)
trap 'rm -f "$build/source"; rmdir "$build"' EXIT
cc -Wall -Werror "$fixture/source.c" -o "$build/source" $(pkg-config --cflags --libs libpipewire-0.3)

timeout 12 bwrap --ro-bind / / --dev /dev --proc /proc --tmpfs /run --tmpfs /tmp \
  --unshare-net --unshare-pid --die-with-parent --clearenv --setenv PATH "$PATH" \
  ${PIPEWIRE_CONFIG_DIR:+--setenv PIPEWIRE_CONFIG_DIR "$PIPEWIRE_CONFIG_DIR"} \
  ${PIPEWIRE_MODULE_DIR:+--setenv PIPEWIRE_MODULE_DIR "$PIPEWIRE_MODULE_DIR"} \
  --ro-bind "$build/source" /tmp/source --ro-bind "$test_bin" /tmp/reader --chdir /tmp \
  bash -seu -o pipefail <<'RUN'
export HOME=/tmp XDG_RUNTIME_DIR=/run PIPEWIRE_REMOTE=pipewire-0
export TEST_STREAM_SOCKET=$XDG_RUNTIME_DIR/$PIPEWIRE_REMOTE
cat > /tmp/stream.conf <<'CONFIG'
context.properties = { core.daemon = true core.name = pipewire-0 support.dbus = false }
context.spa-libs = { support.* = support/libspa-support }
context.modules = [
  { name = libpipewire-module-protocol-native }
  { name = libpipewire-module-spa-node-factory }
  { name = libpipewire-module-client-node }
  { name = libpipewire-module-access }
  { name = libpipewire-module-link-factory }
]
context.objects = [
  { factory = spa-node-factory args = { factory.name = support.node.driver node.name = Dummy-Driver priority.driver = 200000 } }
]
CONFIG
pipewire -c /tmp/stream.conf &
daemon=$!
trap 'kill "$daemon" ${producer:-} ${reader:-} 2>/dev/null || true' EXIT
until test -S "$TEST_STREAM_SOCKET"; do kill -0 "$daemon"; sleep .02; done
/tmp/source &
producer=$!
/tmp/reader --ignored --nocapture &
reader=$!
# No session manager. Wait for both ports and link only the fixture pair.
while kill -0 "$producer" "$reader"; do
  out=$(pw-link -oI | awk '/synthetic:/ {print $1}')
  input=$(pw-link -iI | awk '/reader:/ {print $1}')
  if [[ $out && $input ]]; then
    pw-link "$out" "$input"
    wait "$reader"
    exit 0
  fi
  sleep .02
done
exit 1
RUN
