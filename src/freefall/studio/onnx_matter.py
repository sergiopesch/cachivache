"""Local matting models (ONNX Runtime on the laptop's CPU) for the studio view.

Step B tries local models first (ADR 0004); a hosted matting provider is
set up only if none passes the checks on the ThinkPad. Each preset says how a
model wants its input and what its output means; the weights live at user
level under `models/` (project/LOCAL-LAYOUT.md) and are never in the repo.

Needs onnxruntime and numpy, imported lazily so the rest of the brain runs
without them. They become a `matting` extra (installed by the desktop app's
install.sh) once the ThinkPad bench has picked the model.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from PIL import Image


@dataclass(frozen=True)
class Preset:
    """How one model family is fed and read."""

    side: int  # the model's working resolution
    keep_aspect: bool  # True: short side `side`, both sides a multiple of 32; False: side x side
    mean: tuple[float, float, float]
    std: tuple[float, float, float]
    sigmoid: bool  # the output is a logit (apply sigmoid) rather than alpha in 0..1
    license: str


PRESETS = {
    # MODNet (Apache-2.0): portrait matting, fast, trained on people.
    "modnet": Preset(512, True, (0.5, 0.5, 0.5), (0.5, 0.5, 0.5), False, "Apache-2.0"),
    # BiRefNet lite (MIT): sharper hair and outlines, heavier.
    "birefnet-lite": Preset(1024, False, (0.485, 0.456, 0.406), (0.229, 0.224, 0.225), True, "MIT"),
}


def working_size(preset: Preset, size: tuple[int, int]) -> tuple[int, int]:
    """The (width, height) the model sees for an image of `size`."""
    if not preset.keep_aspect:
        return preset.side, preset.side
    w, h = size
    short = min(w, h)
    # Integer maths: a float scale can land just under a multiple of 32.
    return max(32, w * preset.side // (short * 32) * 32), max(32, h * preset.side // (short * 32) * 32)


class OnnxMatter:
    """A `Matter` (see cutout.py) backed by an ONNX model.

    `session` is anything with onnxruntime's `get_inputs()` and `run()`, so
    tests can pass a fake; `load` builds the real one."""

    def __init__(self, session, preset: Preset):
        import numpy as np

        self.np = np
        self.session = session
        self.preset = preset
        self.input = session.get_inputs()[0].name
        mean = np.array(preset.mean, dtype=np.float32).reshape(3, 1, 1)
        std = np.array(preset.std, dtype=np.float32).reshape(3, 1, 1)
        # (x / 255 - mean) / std == x * a + b, computed once
        self._a = (1.0 / (255.0 * std)).astype(np.float32)
        self._b = (-mean / std).astype(np.float32)

    @classmethod
    def load(cls, path: str | Path, preset: str, threads: int | None = None) -> OnnxMatter:
        import onnxruntime as ort

        if preset not in PRESETS:
            raise ValueError(f"unknown matting preset {preset!r}")
        opts = ort.SessionOptions()
        if threads:
            opts.intra_op_num_threads = threads
        opts.graph_optimization_level = ort.GraphOptimizationLevel.ORT_ENABLE_ALL
        session = ort.InferenceSession(str(path), sess_options=opts, providers=["CPUExecutionProvider"])
        return cls(session, PRESETS[preset])

    def at(self, side: int) -> OnnxMatter:
        """The same model at another working side (a multiple of 32): smaller
        is faster and coarser, which suits the preview's pose check."""
        from dataclasses import replace

        if side < 32 or side % 32:
            raise ValueError("the working side must be a multiple of 32")
        return OnnxMatter(self.session, replace(self.preset, side=side))

    def alpha(self, image: Image.Image) -> Image.Image:
        np = self.np
        size = working_size(self.preset, image.size)
        small = image.convert("RGB").resize(size, Image.Resampling.BILINEAR)
        x = np.asarray(small, dtype=np.float32).transpose(2, 0, 1)  # HWC -> CHW
        x = (x * self._a + self._b)[None]
        out = np.asarray(self.session.run(None, {self.input: x})[0], dtype=np.float32)
        out = out.reshape(out.shape[-2], out.shape[-1])
        if self.preset.sigmoid:
            out = 1.0 / (1.0 + np.exp(-out))
        matte = Image.fromarray(np.clip(out * 255.0 + 0.5, 0, 255).astype(np.uint8), mode="L")
        # Back at the photo's own size: cutout.studio composites at full resolution.
        return matte.resize(image.size, Image.Resampling.BILINEAR)
