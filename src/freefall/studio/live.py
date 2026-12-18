"""The photo session on the real camera with the real matting model.

``photos`` is what the brain calls for "take my picture": it loads the
matting model once (kept for the life of the process), opens the camera,
runs studio/shoot.py and closes the camera again, whatever happens.

The model file is named by CACHIVACHE_MATTING_MODEL; without it, the shared
models folder of project/LOCAL-LAYOUT.md is looked in
(``models/matting/modnet.onnx`` beside ``worktrees/`` or ``repo/``, found
from the brain's working directory). With no model, or without the
``matting`` extra (onnxruntime and numpy) in the brain's environment, the
request is refused with a plain line: nothing is downloaded at run time.
"""

from __future__ import annotations

import asyncio
import os
from pathlib import Path

from . import shoot
from .camera import Camera
from .capture import Shutter

ENV = "CACHIVACHE_MATTING_MODEL"
PRESET_ENV = "CACHIVACHE_MATTING_PRESET"
DEFAULT = "modnet.onnx"
PREVIEW_SIDE = 256  # the pose check needs the outline, not the hair

_loaded: dict[tuple[str, str], object] = {}
_lock = asyncio.Lock()


class NotReady(Exception):
    """The studio cannot run on this machine yet. The message is safe to show."""


def model_path() -> Path:
    raw = os.environ.get(ENV, "").strip()
    if not raw:
        here = Path.cwd()
        for base in (here, *list(here.parents)[:2]):
            found = base / "models" / "matting" / DEFAULT
            if found.is_file():
                return found
        raise NotReady("The studio model is not installed yet.")
    path = Path(raw).expanduser()
    if not path.is_file():
        raise NotReady("The studio model file is missing.")
    return path


def _load(path: Path, preset: str):
    try:
        from .onnx_matter import OnnxMatter

        return OnnxMatter.load(path, preset)
    except ImportError:
        raise NotReady("The studio model cannot run here: onnxruntime is not installed.") from None
    except Exception as exc:  # a file that is not this model
        raise NotReady(f"The studio model did not load ({type(exc).__name__}).") from None


async def matter():
    """The matting model, loaded once."""
    path = model_path()
    preset = os.environ.get(PRESET_ENV, "").strip() or "modnet"
    key = (str(path), preset)
    async with _lock:
        if key not in _loaded:
            _loaded[key] = await asyncio.to_thread(_load, path, preset)
        return _loaded[key]


async def photos(show, *, armed: bool = False, camera: Camera | None = None, faces=None, note=None) -> shoot.Session:
    """One hands-free session. Raises NotReady or camera.CameraError; a
    cancelled session (Stop) closes the camera on the way out."""
    full = await matter()
    preview = full.at(PREVIEW_SIDE) if hasattr(full, "at") else full
    cam = camera or Camera()
    await cam.open()
    try:
        return await shoot.run(cam, full, Shutter(armed=armed), show, preview_matter=preview, faces=faces, note=note)
    finally:
        await cam.close()
