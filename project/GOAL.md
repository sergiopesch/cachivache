# Goal

A voice assistant for Sergio's Linux computer that:

1. **Understands him.** Always listening (push to talk as an option), accurate speech recognition
   (English and Spanish). It acts only on requests and shows results on screen; it never speaks
   back (Sergio, 2026-12-16; ADR 0003).
2. **Uses the whole computer for him.** Opens programs, connects Bluetooth devices, changes audio
   and network settings, and does multi-step tasks in apps, with the safety gate in front of every
   action.
3. **Dresses him.** Watches him through the camera live, gives honest feedback on fit, colour and
   occasion, browses online shops to find the best outfit for what he needs to wear, and renders
   the chosen clothes on him.

## What "renders the clothes on him" means, honestly

The ambition is pixel-perfect, with physics, textures and fit. Today that splits into:

- **Achievable now:** a photoreal still of Sergio wearing a product, from a photo of him and the
  shop's product image (diffusion virtual try-on).
- **Research grade:** live video try-on on a consumer GPU (2026 papers such as LiveMirror and
  WearAct). Expect latency and artefacts.
- **Not achievable in general:** true cloth physics and exact fit. That needs a body scan, 3D
  garments and fabric parameters, which shops do not publish.

We build toward the ambition stage by stage and say clearly which level each stage delivers.

## Non-goals (for now)

- Windows and macOS. Upstream keeps those; we do not touch `app/` or `clients/windows/`.
- Buying anything without Sergio's explicit confirmation.
