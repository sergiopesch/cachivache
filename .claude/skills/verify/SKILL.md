---
name: verify
description: Check a change by really running cachivache (brain plus Linux client) with fake parts, from a fresh clone and without a screen. Use before calling a change done.
---

# Verify a change by running it

Tests passing is not the same as the feature working. Run the part you changed the way Sergio
would use it, and show the output in the PR. Everything here is offline: a scripted model, a
simulated desktop, dry run, no keys, no sound. It works in a cloud session.

## Set up (once per clone)

```sh
make venv
cargo build --locked --manifest-path clients/Cargo.toml -p freefall-linux
```

## Run it

Start the brain on a spare port (never 8765, which Sergio's own app uses) and stop it when done:

```sh
.venv/bin/freefall serve --port 8791 --provider fake:demo --decider fake --stt fake:search \
  > .scratch/verify-brain.log 2>&1 &
BRAIN=$!
sleep 4
clients/target/debug/freefall-linux --brain ws://127.0.0.1:8791/v1/session --fake \
  --mode dry-run --text "Turn the volume down"
kill $BRAIN
```

A request that worked prints a `session` line and one `c_... ok=true` line per command. An
instant command such as the volume one is a single line; "Show me a dry run" goes through the
scripted planner and prints five.

## For every change

1. Send the request that exercises what you changed, in the words Sergio would say: long,
   with fillers, in English and in Spanish where it applies ("Pon el volumen al 30%").
2. Try something that must not work and confirm it is refused or reported, not silently
   dropped: a request the feature should turn down, a missing `--wav` file, a brain that is
   not running.
3. Read `.scratch/verify-brain.log` for errors, and paste the client output into the PR.

## What this cannot show

- The desktop app, tray and cards need GTK and a display: CI's `linux-e2e` job runs them
  (`clients/linux/scripts/e2e.sh`, `clients/linux/desktop/tests/`). Locally they need the
  packages listed in `.github/workflows/ci.yml`.
- The microphone, Wayland portals, Spotify, real shops and hosted models only exist on the
  ThinkPad. Follow "Testing on the shared machine" in `AGENTS.md`, and never say a feature is
  ready for Sergio before its real path ran on the build the desktop app launches.
- Speed claims need the interleaved before and after runs described in `AGENTS.md`.
