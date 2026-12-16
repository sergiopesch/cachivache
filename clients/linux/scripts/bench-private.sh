#!/usr/bin/env bash
# Time X11 Private-mode capture (listing, then grab) of the GTK fixture with
# another app's window over it, on Xvfb in a private D-Bus session (same
# setup as e2e.sh). Nothing on a real screen is read. Prints the time to the
# first painted listing and the median and p95 per frame.
#
#     clients/linux/scripts/bench-private.sh [runs]
set -euo pipefail

ROOT=$(cd "$(dirname "$0")/../../.." && pwd)
SCRATCH="$ROOT/.scratch/linux-bench-private"
FIXTURE_PYTHON=${FIXTURE_PYTHON:-/usr/bin/python3}
RUNS=${1:-20}

if [ -z "${FREEFALL_E2E_INNER:-}" ]; then
  mkdir -p "$SCRATCH"
  exec env FREEFALL_E2E_INNER=1 dbus-run-session -- "$0" "$@"
fi

PIDS=()
cleanup() {
  for p in "${PIDS[@]}"; do kill "$p" 2>/dev/null || true; done
}
trap cleanup EXIT

# Our own X server on a free display number (Xvfb picks it and writes it to
# the pipe), never a display that already exists. Fail if it did not start.
exec {DISPLAY_FD}<> <(:)
Xvfb -displayfd "$DISPLAY_FD" -screen 0 1280x800x24 -nolisten tcp +extension COMPOSITE +extension RANDR \
  >"$SCRATCH/xvfb.log" 2>&1 &
XVFB_PID=$!
PIDS+=($XVFB_PID)
DISPLAY_NUM=""
read -r -t 10 -u "$DISPLAY_FD" DISPLAY_NUM || true
if [ -z "$DISPLAY_NUM" ] || ! kill -0 "$XVFB_PID" 2>/dev/null; then
  echo "Xvfb did not start:" >&2
  cat "$SCRATCH/xvfb.log" >&2
  exit 1
fi
export DISPLAY=":$DISPLAY_NUM"
# Never the real desktop: no Wayland, GTK on our X server only.
unset WAYLAND_DISPLAY
export GDK_BACKEND=x11

# The accessibility bus (at-spi2-core). The registry daemon starts on demand.
LAUNCHER=""
for c in /usr/libexec/at-spi-bus-launcher /usr/lib/at-spi2-core/at-spi-bus-launcher /usr/lib/at-spi-bus-launcher; do
  [ -x "$c" ] && LAUNCHER="$c" && break
done
if [ -z "$LAUNCHER" ]; then
  echo "at-spi-bus-launcher not found: install at-spi2-core" >&2
  exit 2
fi
"$LAUNCHER" --launch-immediately >"$SCRATCH/atspi.log" 2>&1 &
PIDS+=($!)
export NO_AT_BRIDGE=0 GTK_A11Y=atspi
sleep 0.5

start_fixture() { # status name color x y
  rm -f "$1"
  "$FIXTURE_PYTHON" "$ROOT/clients/linux/fixtures/gtk_fixture.py" "$1" --name "$2" --color "$3" --at "$4" "$5" \
    >"$1.log" 2>&1 &
  PIDS+=($!)
  for _ in $(seq 200); do
    [ -s "$1" ] && return 0
    sleep 0.05
  done
  echo "fixture $2 did not start:" >&2
  cat "$1.log" >&2
  exit 1
}

start_fixture "$SCRATCH/target.json" freefall-fixture '#2050c0' 100 100
start_fixture "$SCRATCH/other.json" freefall-other '#e02020' 300 200
sleep 1

FREEFALL_FIXTURE_STATUS="$SCRATCH/target.json" cargo run --quiet --release --locked \
  --manifest-path "$ROOT/clients/Cargo.toml" -p freefall-linux --example bench_private -- "$RUNS"
