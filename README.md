# Cachivache

A Linux assistant that does things on your desktop when you ask: open apps, set the volume,
switch audio output, connect paired Bluetooth devices and join saved Wi-Fi networks.
It understands typed requests in English and Spanish. **Dry run is the default**, so nothing
on your desktop changes until you switch it off.

<img src="assets/cachivache-commands.gif" width="900" alt="Three Linux dry runs return ok=true for opening Firefox, setting the volume to 30% and connecting headphones.">

*Animated transcript of three dry runs in `clients/target/debug`. `grep` shows only the results.*

## Try it (no API key)

You need Git, Make, Python 3.11+ with `venv`, and Rust 1.98.1. The first build downloads
dependencies; the demo then runs offline. In one terminal:

```sh
git clone https://github.com/sergiopesch/cachivache.git && cd cachivache
make venv
cargo build --locked --manifest-path clients/Cargo.toml -p freefall-linux
.venv/bin/freefall serve --provider fake:demo --decider fake --stt fake:search
```

In a second terminal, from the same folder:

```sh
clients/target/debug/freefall-linux --fake --mode dry-run --text "Show me a dry run"
```

<img src="assets/cachivache-linux.png" width="900" alt="The five-step demo returns five ok=true lines and confirms that it sent no input.">

Look for five `ok=true` lines. `--fake` uses a simulated desktop, so your screen is never read.
Then try a real request in place of the text: `Open Firefox`, `Set the volume to 30%`,
`Switch the audio to Speakers`, `Connect my headphones` or `Connect to Wi-Fi Office`.

To run against your real desktop, drop `--fake`. Before you do:

- The client captures your screen, even in dry run, and a hosted model may receive screenshots
  and your request.
- `--private NAME` limits capture to one app, but the model can still receive that app's
  accessibility text, including labels and field values (never password fields). On Wayland,
  pick the right window in the sharing dialogue: the portal cannot check which app owns it.
- On Wayland, install the PipeWire development headers and Clang and build with
  `--features pipewire`.
- To stop, use the shortcut your desktop assigns (usually **Super+Esc**) on Wayland, or
  **Esc twice** on X11. If there is no shortcut, press **Ctrl+C** in the client terminal.

Details are in the [Linux client guide](clients/README.md#linux-client).

## Status

| Works today | Not built yet |
| --- | --- |
| Desktop capture on GNOME Wayland and X11, with a stop shortcut | Voice: push to talk and spoken replies |
| Apps, volume, audio output, Bluetooth, Wi-Fi through system tools | Camera outfit feedback |
| Typed requests in English and Spanish | Shopping and virtual try-on |

The goal is a voice-driven dressing assistant that looks at your outfit through the camera,
finds clothes in your size and budget and shows them on you. Checkout always waits for your
confirmation. See the [goal](project/GOAL.md), [roadmap](project/ROADMAP.md) and latest
[handoff notes](project/HANDOFF.md).

## Contributing

Start with [AGENTS.md](AGENTS.md). Run `make test-brain` and `make test-linux` before you push.

## Licence

Cachivache is a Linux-only fork of [Freefall](https://github.com/walidboulanouar/freefall)
by the Freefall contributors, under the [MIT licence](LICENSE). The commands are still called
`freefall` and `freefall-linux`.
