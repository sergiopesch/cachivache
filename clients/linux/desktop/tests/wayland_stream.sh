#!/usr/bin/env bash
# Only for a disposable cloud machine with the headless GNOME fixture.
set -euo pipefail
cd "$(dirname "$0")/../../../.."
tests=clients/linux/desktop/tests
target=${CARGO_TARGET_DIR:-clients/target}/debug
cargo build --locked --offline --manifest-path clients/Cargo.toml -p freefall-linux --features pipewire --lib
mkdir -p .scratch
build=$(mktemp -d .scratch/paint-time.XXXXXXXX)
trap 'rm -f "$build/reader"; rmdir "$build"' EXIT
rustc --edition=2021 -L "dependency=$target/deps" --extern "freefall_linux=$target/libfreefall_linux.rlib" \
  "$tests/wayland_stream.rs" -o "$build/reader"

for height in 768 960; do
  timeout -k 2 25 bwrap --ro-bind / / --tmpfs /tmp --tmpfs /run --ro-bind "$build/reader" /run/reader \
    --dev /dev --proc /proc --unshare-net --unshare-pid --die-with-parent \
    env -i PATH=/usr/bin:/bin LANG=C.UTF-8 HOME=/tmp/home XDG_RUNTIME_DIR=/tmp/run \
    GSETTINGS_BACKEND=memory GDK_BACKEND=wayland GSK_RENDERER=cairo \
    LIBGL_ALWAYS_SOFTWARE=1 GTK_A11Y=none XDG_SESSION_TYPE=wayland \
    CACHIVACHE_TEST_SURFACE=visible-frame CACHIVACHE_TEST_STREAM=1 HEIGHT="$height" \
    bash -seu -o pipefail <<'INNER'
mkdir -m700 "$HOME" "$XDG_RUNTIME_DIR"
dbus-run-session -- bash -ec '
  export DBUS_SYSTEM_BUS_ADDRESS="$DBUS_SESSION_BUS_ADDRESS"
  pipewire -c "$PWD/clients/linux/tests/stream_time/pipewire.conf" &
  daemon=$!
  until test -S "$XDG_RUNTIME_DIR/pipewire-0"; do kill -0 "$daemon"; sleep .02; done
  case "$(gnome-shell --version)" in
    *" 48."*) set -- --sm-disable ;;
    *" 50."*|*" 50") set -- --force-animations ;;
    *) set -- ;;
  esac
  exec gnome-shell "$@" --headless --no-x11 --virtual-monitor=1366x"$HEIGHT" \
    --wayland-display=cv-target-test \
    --automation-script="$PWD/clients/linux/desktop/tests/wayland_target.mjs"
' > /tmp/verdict || { cat /tmp/verdict; exit 1; }
cat /tmp/verdict
grep -q '^Stream check passed' /tmp/verdict
grep -q '^Cancellation check passed' /tmp/verdict
INNER
done
