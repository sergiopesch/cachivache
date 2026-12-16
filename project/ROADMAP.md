# Roadmap

Each stage must run on Sergio's real machine (`MACHINE.md`) before the next one starts.
Workstreams for the current stages live in `workstreams/`.

North Star (Sergio, 2026-12-16): the wardrobe try-on demo, ADR 0004 and
`workstreams/north-star-wardrobe.md`. Stages 3 to 7 aim at it; results show as cards on the stage window.
Stage 6 (live try-on) is a stretch spike and not a prerequisite for 5b or 7: the demo order is
3, 4, 5, 5b, 7.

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
| 5b. 3D avatar | Body shape (SAM 3D Body) and a spinnable Gaussian avatar (LHM) from guided photos, built on a cloud GPU worker, shown in the stage (ADR 0004). | `gpu-worker/` (new, Codex) | planned |
| 7. Physics try-on | Estimated sewing pattern and fabric per garment, draped on his body with a GPU cloth solver (Newton), baked and shown as a 3D turntable, ending with the catwalk finale (avatar walks the outfit, ADR 0004). An estimate, not the brand's real pattern. | `gpu-worker/`, `tryon/` (Codex) | planned |
| 6. Live try-on | Garment rendered on him in the camera feed in near real time. | `tryon/` | research, stretch (not a prerequisite) |
