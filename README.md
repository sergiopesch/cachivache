<h1>
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="assets/cachivache-dark.svg">
    <img src="assets/cachivache-light.svg" width="288" alt="Cachivache">
  </picture>
</h1>

**Type a request in English or Spanish and Cachivache controls your Linux desktop.**

![On GNOME, Cachivache opens a new Firefox window, sets the volume to 30% and raises it to 70% in Spanish. A dry run plans a Bluetooth connection. Stop interrupts the next run.](assets/cachivache-desktop.gif)

*Recorded on [GNOME X11](scripts/demo/README.md) with a virtual speaker. Dry run is the default.*

## How it works

![The Linux client captures via the Wayland portal and PipeWire or X11, with app text from AT-SPI. Instant commands and the model planner pass through a safety gate. Dry runs make no changes. Approved actions use desktop launchers, wpctl, BlueZ or NetworkManager.](assets/cachivache-linux.svg)

## Try it (no API key)

You need Git, Make, Python 3.11+ with `venv`, and Rust 1.98.1. The first build downloads
dependencies. The demo runs offline. Start the server in one terminal.

```sh
git clone https://github.com/sergiopesch/cachivache.git && cd cachivache
make venv
cargo build --locked --manifest-path clients/Cargo.toml -p freefall-linux
.venv/bin/freefall serve --provider fake:demo --decider fake --stt fake:search
```

Run the client in a second terminal from the same folder.

```sh
clients/target/debug/freefall-linux --fake --mode dry-run --text "Show me a dry run"
```

Look for [five `ok=true` lines](assets/cachivache-linux.png). With `--fake`, the client uses a
simulated desktop and never reads your screen. Try `Open Firefox` or `Pon el volumen al 30%`.

## Before sharing your screen

Remove `--fake` to use your desktop. Keep `--mode dry-run` to preview actions.

- The client captures your screen, even in dry run, and a hosted model may receive screenshots
  and your request.
- `--private NAME` limits capture to one app, but the model can still receive that app's
  accessibility text, including labels and field values (never password fields). On Wayland,
  pick the right window in the sharing dialogue. The portal cannot check which app owns it.
- On Wayland, install the PipeWire development headers and Clang and build with
  `--features pipewire`.
- To stop, use the shortcut your desktop assigns on Wayland (usually **Super+Esc**) or
  press **Esc twice** on X11. If there is no shortcut, press **Ctrl+C** in the client terminal.

Details are in the [Linux client guide](clients/README.md#linux-client).

## Status

| Works today | Not built yet |
| --- | --- |
| Desktop capture on GNOME Wayland and X11, with a stop shortcut | Push-to-talk voice input and spoken replies |
| App launching, volume, audio output, paired Bluetooth devices and saved Wi-Fi networks | Camera outfit feedback |
| Typed requests in English and Spanish | Shopping and virtual try-on |

Our [goal](project/GOAL.md) is a voice assistant that helps you choose an outfit, find clothes
in your size and budget and try them on virtually. Checkout will need your confirmation.
See the [roadmap](project/ROADMAP.md) and [handoff notes](project/HANDOFF.md).

## Contributing

Start with [AGENTS.md](AGENTS.md). Run `make test-brain` and `make test-linux` before you push.

## Licence

Cachivache is a Linux-only fork of [Freefall](https://github.com/walidboulanouar/freefall)
by the Freefall contributors, under the [MIT licence](LICENSE). The commands are still called
`freefall` and `freefall-linux`.
