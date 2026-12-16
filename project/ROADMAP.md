# Roadmap

Each stage must run on Sergio's real machine (`MACHINE.md`) before the next one starts.
Workstreams for the current stages live in `workstreams/`.

Speed is a standing goal for every stage (Sergio, 2026-12-15): aim for 10x faster, leaner and
more accurate, and prove it with before and after numbers. See `workstreams/speed.md`.

| Stage | Outcome | Main paths | Status |
| --- | --- | --- | --- |
| 0. Baseline | Upstream brain + `freefall-linux` run on Sergio's desktop in dry-run, with the fake model and then a real model. Wayland portals verified on a real session. | `clients/linux/`, `project/MACHINE.md` | next |
| 1. Voice | Continuous listening with a visible mic indicator and mute (push to talk as an option), PipeWire mic, local speech-to-text, a local act-or-ignore gate, results on a local panel. No spoken replies (ADR 0003). Reuse lessons from VOCO. | `clients/linux/`, `src/freefall/audio/` | planned |
| 2. Computer control | `open` implemented with .desktop launchers; typed system tools for Bluetooth (BlueZ D-Bus), audio (PipeWire/wpctl), Wi-Fi (NetworkManager), all through the safety gate. Small tray UI with mode switch and stop. | `src/freefall/system/` (new), `clients/linux/` | planned |
| 3. Camera stylist | Webcam frames to a vision model; feedback on fit, colour, occasion, weather and calendar shown on the result panel (no voice back, ADR 0003). | new `src/freefall/stylist/` | planned |
| 4. Shopping agent | Finds items in his size, budget and style; builds outfits; checkout always asks first. Prefer retailer APIs and product feeds over scraping. | new `src/freefall/shop/` | planned |
| 5. Try-on stills | Photoreal image of Sergio wearing a chosen item. Local GPU or hosted API. | new `tryon/` | planned |
| 6. Live try-on | Garment rendered on him in the camera feed in near real time. | `tryon/` | research |
| 7. Physics-accurate try-on | Drape and fit from body measurements and 3D garments. | | research |
