# 0004. North Star demo: cards on a stage, image try-on first, cloth simulation on a cloud GPU

- Status: accepted (Sergio set the North Star on 2026-12-16 and asked for the best approach;
  Claude researched and decided it under his standing rule to work independently; Codex owns the
  3D and physics parts)
- Date: 2026-12-16
- Full write-up with sources: https://claude.ai/artifact/TJVAQa8nEeE8k8MjnswYqW
- Builds on: ADR 0003 (listen, decide locally, act through tools, show the result)

## Context

Sergio's North Star: he says "help me update my wardrobe, my top three brands are Burberry, Zara
and Uniqlo". Cachivache searches those shops, picks the most suitable clothes for him from a camera
image of him (laptop camera or his phone), turns one image into a studio view and a 360 degree
avatar, and tries each item on that avatar with physics-based cloth behaviour, extremely fast, as one
end-to-end demo. He also asked how cachivache should show information, and suggested cards.

Constraints: the ThinkPad has a Radeon 780M and no NVIDIA GPU (`MACHINE.md`); no Google AI plan,
cloud work is pay as you go; no voice back and tools before GUI control (ADR 0003); purchases always
ask; frames stay local unless he picked a cloud step. Facts were checked on 2026-12-16 (write-up).

## The demo story (Sergio, 2026-12-16 18:17)

He speaks; cachivache never answers by voice, it only acts and shows. In order:

1. Basic actions: "put some music on" (Spotify through its API, not by driving the app), "turn the
   volume down". System action cards, near instant.
2. "Take my picture": guided capture, the photos are stitched into a 3D avatar shown as a studio
   view he can spin.
3. "I need to upgrade my wardrobe. My three favourite shops are Burberry, Zara and Uniqlo. I'm 30.
   What do you recommend I try?": product cards, three outfits with reasons, each tried on his
   photo and then draped on his avatar.

The basics run on the fastest path; the best models and most of the budget go to the clothing part
(4K try-on hero shots, premium image refinement, the physics drape). Direct integrations for step 1
(Spotify, Brave, other tools) belong to the build thread. Sergio is comfortable with his images
going to cloud providers (18:30), with accuracy as the priority; this ADR covers steps 2 and 3 and the
stage that shows all three.

## Decision

1. **Display: typed cards on one stage window.** The brain sends card kinds plus data, never HTML
   or pixels, on a separate owner-only stage contract: its own endpoint (`/v1/stage`, on a Unix socket) and schema
   (`protocol/stage.v1.json`), versioned on its own. The shared `/v1/session` schema and the
   upstream Rust and Swift event lists stay untouched, so step A needs no `clients/core/` or `app/`
   change. The brain keeps one stage hub: any authenticated publisher (the voice client's session included) publishes cards
   to it, and every connected stage receives them, so a card from a spoken request reaches the
   stage even though the voice client owns its own session socket. Card actions come back on the
   stage socket and are routed to the session that published the card.
   - **Stage authentication: owner-only, no TCP listener.** The stage contract is served on a
     Unix socket in the private `~/.freefall/` directory (0700, owner checked), next to the existing
     owner-only control socket (`socket_path()` in `src/freefall/server/__init__.py`), and the
     brain also checks the peer's user id (`SO_PEERCRED`) on every connection. The GTK host, not
     the web page, connects to it and bridges cards and actions into the WebKit view through a
     script message handler; the page loads from a local custom URI scheme and has no network
     access to the brain. A per-launch random token from the desktop app (0600 file in
     `$XDG_RUNTIME_DIR`) is a second check, so only the stage this app started is subscribed.
     Cards, confirmations included, are published only to connections that passed these checks,
     and only those may send actions. `/v1/session` keeps its existing origin restriction.
   - **Who may publish.** Only sessions tied to this desktop launch publish to the stage: the voice
     client started by the app presents the same launch credential as a WebSocket handshake header
     (no `/v1/session` schema change), and the brain marks only those sessions as stage
     publishers. Cards from any other session are never shown; a test proves an unrelated session's
     cards do not reach the stage.
   - **Stage readiness.** The desktop app checks the stage separately from the brain port, and the
     stage counts as ready only after a successful authenticated connection with this launch's
     credential (a socket left by an earlier launch that rejects the new token is not ready). If it
     adopted a brain it did not start and that brain has no stage, or rejects this launch's token
     (tested), voice keeps working,
     answers fall back to notifications, and the status window says so with a restart option that
     appears only for a brain the app started itself; it never stops a process it did not start.
   - **Action checks.** The brain accepts an action only if it names a card that is still live in
     the hub and an action id that card offered, and routes it only to the session that published
     that card; an action for a dismissed or unknown card, an action the card never offered, or
     one whose session has ended is rejected and logged without content. Exception: Undo and
     Dismiss belong to the card, not the session. The voice client's session ends when its request
     is done, so the hub keeps each reversible action's undo record with its card and runs Undo
     itself through the same gated path (dry run, safety gate, Stop) for as long as the card is
     live. Profile Delete is card-owned too: clicking it makes the hub open a fresh confirm card
     bound to the current profile revision (a recapture in between voids it). Other confirmations
     still need their live session. Tests click Undo and Delete after the voice request has
     returned.
   - Step A ships offline rejection tests for each of these cases (another user's peer id, no token,
     wrong token, unknown or dismissed card, action not offered, ended session).
   A prewarmed GTK 4 window from the desktop app hosts a WebKitGTK web view that renders the cards
   (one focus card, a rail of earlier cards, a status line with the live transcript). The web view
   is chosen for WebGL: the 3D avatar card needs three.js with Gaussian splats and glTF. Card kinds:
   status line, answer, results, info, system action (Undo), confirm, did you mean, camera, profile,
   products, outfit, try-on, avatar 3D, compare. GNOME notifications (PR 171) stay for one-line
   answers while the stage is hidden. ADR 0003's masking rule applies to the stage.
2. **Capture.** The laptop webcam through the GNOME camera portal for quick looks; for the avatar,
   the phone as a USB webcam (Android 14 QPR1+, UVC, up to 1080p MJPEG) or, failing that, phone
   photos shared over GSConnect. Bluetooth is not a video route. A guided three-pose capture (front,
   side, back) with local framing, blur and light checks.
   **Hands-free (Sergio, 18:26):** he never touches the computer or the phone. He says "take my
   picture"; the camera card shows a live preview and a pose outline, and the shutter fires by
   itself when a local pose check sees him in the right position and still (a short countdown is
   shown, not spoken); "again" retakes. The USB webcam route allows this; GSConnect sharing needs a
   tap on the phone, so it stays a fallback only. Arming the shutter is an action that saves photos
   of him, so it needs a live-mode decision from the safety gate first, taken when the capture
   request is accepted; in dry run the camera card shows the preview and pose check and a
   successful pose check saves nothing (tested). An armed shutter (waiting for a pose or counting down) is a
   pending action: the existing Stop shortcut disarms it through the desktop app even after the
   voice request has returned, and a test stops during the countdown and checks no photo exists. The frames are not literally stitched: cloud
   models reconstruct from them. The studio view is his real pixels: a matting model (local on the
   laptop first, set up and validated in step B) cuts him out and he is placed on white, and the body shape and the Gaussian avatar come from the GPU worker,
   all from the same three frames.
   **Likeness is the acceptance bar:** skin tone, hair (colour, texture, line), face and build must
   read as him. The avatar card shows his captured front frame next to the render, and an avatar
   that fails his eye is rebuilt, never silently kept. No beautifying or skin smoothing by default. The profile (chosen photos, body shape,
   avatar, sizes, region, budget) is stored encrypted under `~/.local/share/cachivache/profile/`
   with its key in the GNOME keyring, and can be deleted from the profile card. Deleting it always
   asks first on a confirm card (click or key), independent of the session's confirmation setting;
   declining, or a stage that cannot show the prompt, leaves the profile intact.
3. **Shops through data, not browsing.** A product-data API (Channel3: text, image and brand
   search, URL lookup, 150M+ products, 15,000+ retailers) first; Brave Search with `site:` per
   brand as discovery fallback; one plain request per chosen product page for its schema.org Product
   data. Everything becomes one normalised product record (brand, price, sizes in stock, images,
   composition, size chart, URL). A rules filter (size, budget, season) then one vision-and-text
   ranking call build three outfits with reasons. No checkout; opening the product page is allowed.
4. **Avatar: three artefacts, built once, cached.**
   - **Studio view, unaltered (Sergio, 18:30: "make sure my images are not altered").** A matting
     model removes the background and he is composited onto white; no generative repainting.
     Inside the matte every pixel is identical to the capture, checked automatically against the
     original (only the edge of the matte may differ). The three shots appear as a studio
     front, side and back set; this is also the base for image try-on.
   - **Body shape:** Meta SAM 3D Body (Momentum Human Rig) as collider and measurements.
   - **3D avatar:** a Gaussian avatar from LHM (Apache 2.0) for the spinnable view and the walk.
     This one is a reconstruction, not his pixels, and the card says so; likeness is its bar.
     Single-image LHM uses only the front frame, so the E spike verifies a multi-view path (LHM++
     or equivalent) that takes the front, side and back frames and checks the side and back
     renders against those captures; if no multi-view path holds up, the side and back frames are
     references for the likeness check and the body shape, not reconstruction inputs, and the
     card says so.
   - Until the 3D path exists, the studio set itself is the turntable (real views, no generation).
5. **Try-on in two layers, labelled as such on the card.**
   - Layer 1, image try-on, for the look in seconds: a provider interface with FASHN (v1.6, Max)
     first and Gemini 3.1 Flash Image second. To keep him unaltered, the result is composited back
     onto his original studio pixels outside the garment's region, so only the garment area is
     generated; face, hair, skin and background stay his real pixels (checked like the studio
     view). Items: jacket, T-shirt, jeans, shoes (shoes through FASHN Max, which lists them).
     Skin the capture never saw (forearms when a long sleeve becomes a T-shirt) can only be
     generated. The capture card therefore asks for a fitted short-sleeved top and his own shoes
     off-frame or plain, which covers the common try-ons; when a try-on still exposes uncaptured
     skin, that area is generated, outlined on the card as generated, and everything outside the
     garment and newly exposed areas is verified unchanged (step D test). Vertex `virtual-try-on-001` is not used (retires
     2027-01-20).
   - Layer 2, physics try-on, for drape and fit: product images to an estimated sewing pattern plus
     fabric parameters (Image2Garment-style), graded to the chosen size from the size chart, draped
     on his body mesh with NVIDIA Newton's cloth solver (VBD) on a cloud GPU, baked as a short cycle
     with a fit map, rendered with the product texture and optionally refined by an image model that
     keeps the simulated shape. The stage plays it back; spinning is local.
     Solver candidates (amended 2026-12-16 after the Humanoit review,
     `project/research/2026-12-16-humanoit.md`): Newton VBD and NeDO (Neural Deformable Optimizer,
     Apache 2.0, reported about 65 fps for a two-layer outfit, coming to Newton as `SolverNeDO`);
     the F spike measures both on the same garment and body and keeps the faster one that passes
     the visual check. The garment estimate targets a 2D pattern format with curved panel edges and
     seams defined on edge spans (not mesh indices), so the drape mesh resolution can change.
   - **Finale: the catwalk.** The avatar walks a short loop (about 5 to 8 s) in the chosen outfit:
     a walk motion clip drives the LHM avatar (SMPL-X motion), the garments are simulated frame by
     frame along the walk on the GPU worker and baked, and the stage plays it back with a slow
     orbit. It is computed in the background as soon as he picks an outfit. Target: playable
     within 90 s of picking the outfit with a warm GPU (median and p95 over 20 runs, with the
     benchmark command in the PR). If he asks earlier, the stage shows the outfit's try-on with a
     progress ring and starts the catwalk by itself the moment it is ready. First version: one simulated top (T-shirt or jacket) plus jeans; shoes are rigid; true
     layering (jacket over T-shirt) is research grade and comes later.
   - Blender is the offline workshop (pattern clean-up, UVs, fabric presets, reference renders, test
     fixtures), not the runtime: its cloth solver runs on the CPU.
   - Live video try-on (Decart Lucy VTON, hosted, 720p) is a later stretch spike, not part of the
     demo and not a prerequisite for the 3D avatar or physics steps (roadmap stage 6 moves off the
     chain; demo order 3, 4, 5, 5b, 7).
   - The body collider (MHR from SAM 3D Body) and the Gaussian avatar (SMPL-X based, LHM) are
     aligned through Meta's MHR to SMPL-X conversion, so a draped garment sits on the avatar that is
     shown; this alignment is part of the step E to F handoff.
   - LHM keeps the clothes he wore at capture in the avatar's geometry and texture, so a loose
     shirt could poke through a closer-fitting simulated one. The E/F spikes settle this before the
     avatar design is fixed: either a capture base layer (fitted clothes, guided by the camera card)
     or suppressing avatar splats that fall outside the body collider where a garment is draped.
6. **Where things run.** Laptop: voice, router, capture, orchestrator, profile, stage (the 780M only
   renders). Hosted APIs: shop data, vision and ranking, image try-on (and hosted matting only if the local matting model misses the step B checks). A cloud GPU
   worker that scales to zero, with a job API and no data retention: body shape, avatar, garment
   estimate, drape, render. The worker is woken when the router picks the wardrobe tool, so its cold
   start overlaps the shop search. Every cloud step is opt-in and named on its card.
7. **Speed.** Fan out every independent step, stream each result as a card, cache per person
   (avatar), per product and size (garment estimate), and per product, size and an opaque
   profile body revision (drape, fit map and baked cycle), so a recapture never shows a drape made
   for the old body. The catwalk bake has its own key: every participating product and size, the
   walk clip and the body revision, so changing any garment in the outfit, its size or the motion
   never replays an old walk. Every body-dependent artefact lives only in the encrypted local profile; it is
   invalidated when the profile is replaced or deleted, and the GPU worker retains nothing after a
   job. Every profile-derived request (GPU jobs, and hosted matting and image try-on
   calls) carries the profile revision it was started for; the orchestrator drops a late result
   whose revision is no longer current (recapture or deletion while it ran) instead of saving or
   showing it. A recapture or deletion also tells every connected stage to dismiss and drop
   cards built from the old revision (portrait, try-on, drape, avatar), including cards in the
   rail, so nothing from the old body stays visible or can be reopened. Targets (unmeasured), from the end of his sentence: studio set on white
   within 2 s of the last shot; 3D avatar within 30 s with a warm GPU; product cards under 5 s;
   first try-on under 20 s (FASHN states 5 to 17 s); first drape under 90 s; catwalk playable within 90 s
   of picking the outfit, prepared in the background. The demo itself stays short
   (about two minutes) because each step's slow work overlaps his next sentence. Measured as median and p95 over 20 runs per AGENTS.md.

## Ownership and order

| Step | What | Owner |
| --- | --- | --- |
| A | stage contract (`/v1/stage`, `protocol/stage.v1.json`), brain-side stage hub and card publisher, stage window, today's answers and actions as cards | Claude; card look and motion by Codex |
| B | capture, profile, style read, and matting onto white (local model first) | Claude |
| C | shop providers, product record, ranking, product and outfit cards | Claude |
| D | image try-on providers, try-on and compare cards: first 2D demo end to end | Claude |
| E | GPU worker, body shape, Gaussian avatar, 3D card viewer | Codex |
| F | garment estimate, Newton drape, fit map, render, Blender pipeline | Codex; Claude wires it in |
| G | live mirror spike | Codex, later |

Codex starts E and F now as feasibility spikes only: off the ThinkPad, on synthetic data and the
cloud GPU, answering what works, how fast and at what cost, merged as reports and isolated
prototypes in `gpu-worker/` that nothing in the product calls yet. Stage implementation follows the
roadmap rule that each stage works on the ThinkPad before the next starts: E (stage 5b) is wired
into the product once D (stage 5) works on the ThinkPad, and F (stage 7) once E does.
Plan: `project/workstreams/north-star-wardrobe.md`.

## Consequences

- Stage 3 to 7 of the roadmap now aim at one demo; a new 3D avatar step sits between stages 5 and 7.
- The physics is a simulation of an estimated garment, not the brand's real pattern: good for
  silhouette, length and tight or loose, not a tailor's fit. Layered outfits need ordered draping
  and are research grade. From one front photo the avatar's back is guessed; three poses reduce it.
- New paid accounts are needed later (FASHN, Channel3, a GPU provider), each asked when its step
  starts; keys go into the keyring through the keys window. The step that adds a provider also adds
  its key to the keys window and loader (`scripts/linux/keys.sh`, `scripts/linux/with-keys.sh`).
- The stage depends on WebKitGTK 6.0 being available to the system Python on the ThinkPad; if it
  is missing, installing it is a `needs:sergio` item (agents do not use apt).

## Rejected

- Image models only: no fit, no physics, 360 views drift (kept as layer 1).
- Simulation only: looks like a game and arrives last (kept as layer 2).
- Models on the laptop: the 780M has no CUDA.
- Blender or a game engine as the runtime: CPU cloth, or a second heavy renderer next to the stage.
- Browser automation or scraping services for shops: slow, brittle, human-style, terms-of-service
  risk.
- Notifications only, pure GTK widgets, Electron or a browser tab, a full-screen overlay for display.
