# Cachivache desktop app (Linux, GNOME)

One app that runs everything: click **Cachivache** in the app grid (or on the
desktop) and it starts local speech to text, the brain and the voice client,
puts an icon in the top bar, and opens a small status window. Closing the
window keeps it running in the top bar. **Quit** stops everything it started.

```bash
clients/linux/desktop/install.sh            # app grid + desktop icon + settings
clients/linux/desktop/install.sh --uninstall
```

## What you see

- **Top bar icon** (Ubuntu's AppIndicator extension, on by default): the icon
  changes with the state (starting, ready, listening, working, paused, needs
  attention). Its menu shows the state and the last request, and has Show,
  Pause/Resume listening, Restart, API keys…, Open logs folder, Start at login
  and Quit.
- **Status window** (GTK 4 + libadwaita): the state at a glance, the last
  requests with their times, and the state of each part.
- **A notification** when a part fails, with the reason.

The status window follows GNOME’s light, dark and high-contrast settings.
These captures use sample requests and the Cachivache icons from [#271](https://github.com/sergiopesch/cachivache/pull/271).

<p>
  <img src="../../../assets/linux/status/light.png" width="312" alt="Cachivache ready in light mode, with two recent requests and three running services">
  <img src="../../../assets/linux/status/dark.png" width="312" alt="Cachivache ready in dark mode, with the Pause listening button">
</p>

## How it works

| File | What |
| --- | --- |
| `cachivache-app` | launcher; runs the system Python (`/usr/bin/python3`), which has GNOME's PyGObject |
| `cachivache_desktop/services.py` | starts the parts in order (speech to text, brain, voice client), waits for each port, logs to `~/.local/state/cachivache/logs/`, retries a crashed client, stops only what it started |
| `cachivache_desktop/state.py` | reads the voice client's lines into a state (the tests pin the client's wording) |
| `cachivache_desktop/tray.py` | the top bar icon over D-Bus (StatusNotifierItem + DBusMenu) with Gio only, so no AppIndicator typelib or GTK 3 is needed |
| `cachivache_desktop/window.py` | the status window |
| `install.sh` | copies the app to `~/.local/share/cachivache/app/`, installs icons and the app entry, writes `~/.config/cachivache/app.toml` once |

- **Settings** (`~/.config/cachivache/app.toml`): each part is a plain command
  with an optional loopback port. A port that is already answering is used as
  it is and left running on Quit. `install.sh` reads `CACHIVACHE_BRAIN_ARGS`,
  `CACHIVACHE_BRAIN_PORT` and `CACHIVACHE_WHISPER_{SERVER,MODEL,PORT}` for the first write.
- **Safe by default**: local Whisper is required (the installer stops without
  it), the client runs `--mode dry-run` unless `CACHIVACHE_MODE=background`, and
  the brain's per-turn run logs (which include what was said) are off unless
  `CACHIVACHE_RUNS_DIR` is set.
- **App id** `io.github.sergiopesch.Cachivache`: the same id the voice client
  registers with GNOME's portals, so the stop and talk shortcuts GNOME saved
  stay with the app. The installer keeps a previous entry it did not write as
  `….desktop.before-app`.
- **Privacy**: the client log keeps only its own fixed status lines (everything
  else becomes `<N words, not kept>`); other logs lose quoted text and anything
  after "heard". Both unless
  `keep_transcripts = true`. API keys stay in the keyring (`scripts/linux/keys.sh`).
- **Icons**: plain placeholders in `icons/` until the designed set lands in
  `assets/linux/icons/` (issue #166); the installer prefers that folder.

## Tests

- `tests/test_desktop_app.py` (any Python): line parsing, settings, menu, and
  the supervisor with fake services.
- `clients/linux/desktop/tests/tray_dbus.py` and `app_e2e.py` (system Python
  with PyGObject, private session bus): a fake top bar takes the icon, reads the
  menu and clicks Pause, Resume, Start at login and Quit. Run in the Linux e2e job.
