# Cachivache

Cachivache is a Linux assistant that opens apps, adjusts sound, connects paired Bluetooth devices
and switches between saved Wi-Fi networks.
It recognises common typed requests in English and Spanish. **Dry-run mode** is on by default,
so you can try a request without changing your desktop.

![Cachivache running on Linux. All five steps return ok=true and the client confirms that it sent no input.](assets/cachivache-linux.png)

*The Linux client and Python server running locally with a simulated desktop and a scripted model.*

## Try it on Linux

Install Git, Make, Python 3.11 or later with `venv`, and Rust 1.98.1 with Cargo (the version
we test in CI). The first build downloads dependencies. The demo then runs offline without
an API key.

**In the first terminal**, build the client and start the server. Leave it running on
`127.0.0.1:8765`.

```sh
git clone https://github.com/sergiopesch/cachivache.git
cd cachivache
make venv
cargo build --locked --manifest-path clients/Cargo.toml -p freefall-linux
.venv/bin/freefall serve --provider fake:demo --decider fake --stt fake:search
```

**In a second terminal**, run this from the same `cachivache` directory.

```sh
clients/target/debug/freefall-linux --fake --mode dry-run --text "Show me a dry run"
```

Look for five `ok=true` lines and the message shown above. The `--fake` flag supplies a simulated
desktop, so the client never reads your screen. Dry-run mode prevents clicks, typing and system
changes. Press **Ctrl+C** in the first terminal to stop the server.

## What can I ask?

Replace the text after `--text` with one of these requests. A successful dry run doesn’t tell
you whether the app or device is available.

| Request | What Cachivache uses on a real desktop |
| --- | --- |
| Open Firefox | The app’s Linux desktop entry |
| Set the volume to 30% | PipeWire’s default audio output |
| Switch the audio to Speakers | A named output selected with `wpctl` |
| Connect my headphones | BlueZ, for a device you’ve already paired |
| Connect to Wi-Fi Office | NetworkManager, for a network you’ve already saved (Stop rejoins the previous one) |

## Using your own desktop

Without `--fake`, the client captures your screen even in dry-run mode. A hosted model can
receive screenshots and your request. With `--private NAME`, capture is limited to one app,
but the model can also receive text from its accessibility tree, including labels and field values.

- **X11** — Press **Esc twice** to stop. Private capture can briefly black out the target window.
  If the app freezes, the window can stay black until it redraws.
- **Wayland** — Install the PipeWire development headers and Clang, then add `--features pipewire`
  to the build command. In private mode, check that you select the right window in the sharing
  dialogue. Use the stop shortcut your desktop assigns, usually **Super+Esc**.

If the shortcut is unavailable, press **Ctrl+C in the client terminal** to stop capture.
See the [Linux client guide](clients/README.md#linux-client) for details.

## Where we’re heading

We’re testing desktop capture on Linux before adding [push-to-talk](project/workstreams/stage1-push-to-talk.md).
The longer-term goal is a dressing assistant that can use the camera to comment on fit and colour,
find clothes in your size and budget, and show a virtual try-on. These features are on the
[roadmap](project/ROADMAP.md). Checkout will always need your confirmation.

## Contributing

Read the [project goals](project/GOAL.md) and [contributor guide](AGENTS.md).
Run `make test-brain` and `make test-linux` to check both parts locally.

Cachivache is a Linux-only fork of [Freefall](https://github.com/walidboulanouar/freefall)
under the [MIT licence](LICENSE). The executables still use the names `freefall` and `freefall-linux`.
