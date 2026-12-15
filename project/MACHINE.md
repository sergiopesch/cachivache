# Sergio's machine

Target hardware and desktop for every stage. Taken from a read-only survey on 2026-12-15.
Update it when the machine changes.

| Part | Value | Why it matters |
| --- | --- | --- |
| Model | Lenovo ThinkPad, AMD Ryzen 7 PRO 8840HS (8 cores, 16 threads) | |
| OS | Ubuntu 26.04.1 LTS, kernel 6.17 OEM | |
| Desktop | GNOME Shell 50.1 on **Wayland**, XWayland also running | Test the Wayland path of `clients/linux` first: ScreenCast, RemoteDesktop and GlobalShortcuts portals |
| Portals | xdg-desktop-portal with GNOME and GTK backends | GNOME backend provides the portals the client needs |
| Accessibility | AT-SPI bus running; GNOME `toolkit-accessibility` is **off** | Background mode needs it on: `gsettings set org.gnome.desktop.interface toolkit-accessibility true` (ask Sergio first) |
| GPU | Radeon 780M iGPU (amdgpu), 4 GiB carve-out plus shared GTT; **no NVIDIA, no CUDA** | Local STT/TTS fine (CPU, Vulkan or ROCm); diffusion try-on needs a cloud or external GPU |
| NPU | AMD XDNA (Ryzen AI), `/dev/accel0` | Possible later for on-device models |
| RAM / disk | 26 GiB RAM plus 8 GiB swap; about 280 GB free | |
| Audio | PipeWire 1.6.2, WirePlumber, Pulse compat; built-in mics and speaker | Mic through PipeWire; volume via `wpctl`. VOCO already runs as a PipeWire client |
| Bluetooth | One controller, powered on | BlueZ D-Bus or `bluetoothctl` |
| Camera | Integrated Camera (colour plus IR) on `/dev/video0..3`, also a PipeWire camera source | Stage 3 camera input through PipeWire or V4L2 |
| Python | 3.14 only (system and Homebrew); no 3.12/3.13 | Upstream's `local-stt` extra needs 3.12 or 3.13: use `uv venv --python 3.12` (uv downloads it) |
| Toolchains | uv, Rust 1.94.0 plus pinned 1.98.1 (installed for agents), clang, Node 24, ffmpeg, Docker, Podman | |
| Input tools | wtype, xdotool (no ydotool) | |
| Not installed | Ollama, v4l2-ctl, en_US.ISO8859-1 locale | libpipewire-0.3-dev 1.6.2 installed 2026-12-15 for the Wayland build |
| Display | One built-in screen, eDP-1, 3072x1920 | Wayland capture via the GNOME ScreenCast portal works; stop shortcut Super+Escape |
| umask | 002 (Ubuntu default, private user group) | Codex CLI trust check fixed in #22: 60/60 provider tests pass at 002 (2026-12-15) |
| Related code | `~/code/voco` (dictation app), `~/code/voice-lab` | Reuse for push to talk and speech in stage 1 |

## Speed baseline

Measured on the ThinkPad on 2026-12-15 at origin/main 441ce80 (release build, Rust 1.98.1, 16 threads), 30 or 50 runs, true median and nearest-rank p95. The raw logs are in `~/Documents/projects/cachivache/artifacts/claude/thinkpad-retest/`.

| Step | Command | Before (median / p95) | After (median / p95) |
| --- | --- | --- | --- |
| Frame, 3072x1920 BGRx to a 1536x960 JPEG (#29) | `bench_frame -- 30` and `-- 30 3072 1920 --reference` | 53.30 / 57.25 ms | 9.26 / 10.16 ms (5.8x) |
| of which crop, convert and downscale | same | 47.15 / 50.83 ms | 3.03 / 3.95 ms (15.6x) |
| of which JPEG | same | 6.12 / 6.71 ms | 6.20 / 6.53 ms |
| App lookup for `open "Files"`, 55 apps (#26, #30) | `bench_apps -- 50 Files` | 2030 / 2147 µs | 153 / 160 µs (13x) |

JPEG is now two thirds of the frame time, so it is the next client target. The AT-SPI tree read (#32) has not been measured on this machine yet.
