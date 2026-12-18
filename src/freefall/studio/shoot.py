"""One hands-free photo session: camera frames in, studio photos out (ADR 0004 step B).

Ties the pieces together and owns no logic of its own. Every preview frame
is decoded small, matted and turned into a ``Look`` (look.py); the ``Shutter``
(capture.py) decides what the camera card shows and when a pose is taken;
the frame it picks is decoded at full size, cut out onto white and checked
pixel for pixel (cutout.py). A cut-out that fails its check is never shown:
that pose is asked for again.

Photos are returned in memory. Nothing is written anywhere here: saving is
the profile store's job, and only for an armed shutter (``Photo.save``).
"""

from __future__ import annotations

import asyncio
import io
import time
from dataclasses import dataclass, field

from PIL import Image

from . import cutout, look
from .camera import CameraError
from .capture import Look, Shutter, View

LIMIT_S = 120.0  # a session nobody finishes stops by itself, and the camera with it
RETAKES_MAX = 3  # failed cut-outs of one session before it gives up


@dataclass(frozen=True)
class Photo:
    pose: str
    capture: Image.Image  # the camera frame, as decoded
    studio: Image.Image  # the same pixels on white
    matte: Image.Image  # the cleaned matte the studio image was made with
    check: cutout.Check
    save: bool  # the shutter was armed: the store may keep it. Not a record that it did.
    ms: float  # decode + matte + composite + check


@dataclass
class Session:
    """What one run did, for the log and the speed table. No pixels."""

    photos: list[Photo] = field(default_factory=list)
    frames: int = 0  # preview frames checked
    look_ms: list[float] = field(default_factory=list)  # decode + matte + look, per frame
    retakes: int = 0
    ended: str = ""  # done, stopped, timeout, camera, retakes


def decode(jpeg: bytes) -> Image.Image:
    image = Image.open(io.BytesIO(jpeg))
    image.load()
    return image.convert("RGB")


async def run(
    camera,
    matter,
    shutter: Shutter,
    show,
    *,
    preview_matter=None,
    faces=None,
    limit: float = LIMIT_S,
    clock=time.monotonic,
    note=None,
) -> Session:
    """Run the shutter on ``camera`` until every pose is taken, it is stopped,
    the camera fails or ``limit`` seconds pass.

    ``camera`` has ``await next() -> Frame``; ``matter`` mattes the kept
    photo and ``preview_matter`` (default: the same) the small preview
    frames; ``show(view)`` is awaited whenever the camera card changes.
    ``note(line)``, when given, gets one short line whenever the card
    changes and for every shot: phase, pose, hint and the numbers the checks
    measured, never a frame. The caller opens and closes the camera, and
    cancels this to stop."""
    preview_matter = preview_matter or matter
    out = Session()
    started = clock()
    shown: View | None = None

    seen: Look | None = None

    def tell(line: str) -> None:
        if note is not None:
            note(f"{clock() - started:5.1f}s {line}")

    async def put(view: View) -> None:
        nonlocal shown
        if view != shown:
            shown = view
            if seen is None:
                tell(f"{view.phase} {view.step}/{view.of} {view.pose or '-'} hint={view.hint!r}")
            else:
                tell(
                    f"{view.phase} {view.step}/{view.of} {view.pose or '-'} hint={view.hint!r}"
                    + (f" count={view.countdown}" if view.phase == "countdown" else "")
                    + f" saw={seen.pose or ('nobody' if not seen.person else 'unsure')} framed={int(seen.framed)}"
                    f" aspect={seen.aspect:.2f} light={seen.light:.2f} sharp={seen.sharp:.2f} frames={out.frames}"
                )
            await show(view)

    await put(shutter.view)
    while True:
        if shutter.view.phase == "stopped":
            await put(shutter.view)
            out.ended = "stopped"
            break
        if shutter.done:
            out.ended = "done"
            break
        if clock() - started > limit:
            await put(shutter.stop())
            out.ended = "timeout"
            break
        try:
            frame = await camera.next()
        except CameraError:
            await put(shutter.stop())
            out.ended = "camera"
            raise
        t0 = time.perf_counter()
        try:
            seen = await asyncio.to_thread(_look, frame, preview_matter, faces)
        except (OSError, ValueError):
            continue  # a frame that does not decode is no evidence of anything
        out.look_ms.append((time.perf_counter() - t0) * 1000)
        out.frames += 1
        if shutter.view.phase == "stopped":
            continue  # stopped while this frame was checked: the loop ends above
        view, shot = shutter.see(seen)
        if shot is None:
            await put(view)
            continue
        t0 = time.perf_counter()
        try:
            capture, studio, matte, check = await asyncio.to_thread(_cut, frame.jpeg, matter)
        except (cutout.Unaltered, OSError, ValueError):
            # Never show a cut-out that failed its check (or a frame that does
            # not decode): ask for the same pose again.
            if shutter.view.phase == "stopped":
                await put(shutter.view)
                out.ended = "stopped"
                break
            out.retakes += 1
            tell(f"retake {out.retakes}: the cut-out of {shot.pose} failed its check or did not decode")
            if out.retakes > RETAKES_MAX:
                await put(shutter.stop())
                out.ended = "retakes"
                break
            await put(shutter.again())
            continue
        if shutter.view.phase == "stopped":
            # Stop landed while the cut-out ran: that photo is not wanted, and
            # the view computed before it (armed, next pose) is never shown.
            await put(shutter.view)
            out.ended = "stopped"
            break
        ms = (time.perf_counter() - t0) * 1000
        out.photos = [p for p in out.photos if p.pose != shot.pose]
        out.photos.append(Photo(shot.pose, capture, studio, matte, check, shot.save, ms))
        tell(f"taken {shot.pose} cut={ms:.0f}ms size={capture.width}x{capture.height}")
        await put(view)
    return out


def _look(frame, matter, faces):
    image = look.decode_small(frame.jpeg)
    return look.look(frame.t, image, matter.alpha(image), faces)


def _cut(jpeg: bytes, matter):
    capture = decode(jpeg)
    studio, matte, check = cutout.cut(capture, matter)
    return capture, studio, matte, check


def main(argv=None) -> int:
    """Dry run on the real camera: prints what the camera card would show
    and the timings. Saves nothing and shows no window."""
    import argparse
    import statistics

    from .camera import SIZE, Camera
    from .onnx_matter import PRESETS, OnnxMatter

    ap = argparse.ArgumentParser(prog="python -m freefall.studio.shoot", description=main.__doc__)
    ap.add_argument("--model", required=True, help="path of the matting model (.onnx)")
    ap.add_argument("--preset", default="modnet", choices=sorted(PRESETS))
    ap.add_argument("--preview-side", type=int, default=0, help="model side for preview frames (0: the preset's)")
    ap.add_argument("--size", default=f"{SIZE[0]}x{SIZE[1]}")
    ap.add_argument("--seconds", type=float, default=20.0)
    ap.add_argument("--device", default=None)
    args = ap.parse_args(argv)
    w, _, h = args.size.partition("x")
    matter = OnnxMatter.load(args.model, args.preset)
    preview = matter.at(args.preview_side) if args.preview_side else matter

    async def go() -> Session:
        async def show(view: View) -> None:
            print(f"card: {view.phase} pose={view.pose} {view.step}/{view.of} {view.hint or view.countdown}")

        async with Camera(args.device, (int(w), int(h))) as cam:
            try:
                return await run(cam, matter, Shutter(armed=False), show, preview_matter=preview, limit=args.seconds)
            finally:
                first = (cam.first_at - cam.opened_at) * 1000 if cam.first_at else float("nan")
                span = time.monotonic() - (cam.first_at or time.monotonic())
                print(
                    f"camera: first frame {first:.0f} ms, {cam.frames} frames, {cam.frames / span if span else 0:.1f} fps"
                )

    try:
        s = asyncio.run(go())
    except CameraError as exc:
        print(f"camera failed: {exc}")
        return 1
    if s.look_ms:
        ms = sorted(s.look_ms)
        print(
            f"look: n={len(ms)} median {statistics.median(ms):.0f} ms p95 {ms[int(0.95 * (len(ms) - 1))]:.0f} ms"
            f" ended={s.ended} photos={[(p.pose, round(p.ms)) for p in s.photos]}"
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
