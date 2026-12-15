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
| umask | 002 (Ubuntu default, private user group) | Breaks the Codex CLI trust check today (#10) |
| Related code | `~/code/voco` (dictation app), `~/code/voice-lab` | Reuse for push to talk and speech in stage 1 |
