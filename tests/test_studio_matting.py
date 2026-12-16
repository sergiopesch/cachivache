"""Local matting models for the studio view (ADR 0004 step B), driven by a
fake ONNX session: the input tensor each preset builds, how the output
becomes a matte at the photo's own size, and the bench."""

import random

import pytest
from PIL import Image

np = pytest.importorskip("numpy")

from freefall.studio import bench  # noqa: E402
from freefall.studio.cutout import studio  # noqa: E402
from freefall.studio.onnx_matter import PRESETS, OnnxMatter, working_size  # noqa: E402


class FakeSession:
    """Answers with a centred solid box; `logit` answers in logits instead."""

    def __init__(self, logit=False):
        self.logit = logit
        self.seen = []

    def get_inputs(self):
        class Input:
            name = "input"

        return [Input()]

    def run(self, outputs, feeds):
        x = feeds["input"]
        self.seen.append(x)
        h, w = x.shape[2], x.shape[3]
        m = np.zeros((1, 1, h, w), dtype=np.float32)
        m[..., h // 4 : h, w // 4 : 3 * w // 4] = 1.0
        if self.logit:
            m = np.where(m > 0, 20.0, -20.0).astype(np.float32)
        return [m]


def _photo(w=600, h=800, seed=3):
    rng = random.Random(seed)
    return Image.frombytes("RGB", (w, h), bytes(rng.randrange(256) for _ in range(w * h * 3)))


@pytest.mark.parametrize(
    "size,want",
    [((501, 501), (512, 512)), ((512, 512), (512, 512)), ((333, 999), (512, 1536)), ((999, 333), (1536, 512))],
)
def test_the_short_side_is_never_rounded_below_the_preset(size, want):
    assert working_size(PRESETS["modnet"], size) == want


def test_the_bench_never_overwrites_a_photo_and_keeps_its_outputs_private(tmp_path, monkeypatch):
    monkeypatch.setattr(OnnxMatter, "load", classmethod(lambda cls, *a, **k: cls(FakeSession(), PRESETS["modnet"])))
    first, second = tmp_path / "front.png", tmp_path / "front-modnet.png"
    _photo(seed=1).save(first)
    _photo(seed=2).save(second)  # named like the first photo's output
    before = second.read_bytes()
    args = ["--model", "x.onnx", "--preset", "modnet", "--runs", "1", "--out", str(tmp_path)]
    assert bench.main([*args, str(first), str(second)]) == 0
    assert second.read_bytes() == before  # the later input survived
    made = sorted(p.name for p in tmp_path.iterdir())
    assert "front-modnet-2.png" in made and "front-modnet-modnet.png" in made
    assert (tmp_path / "front-modnet-2.png").stat().st_mode & 0o077 == 0


def test_working_sizes_follow_each_preset():
    assert working_size(PRESETS["modnet"], (3000, 4000)) == (512, 672)  # short side 512, multiples of 32
    assert working_size(PRESETS["modnet"], (4000, 3000)) == (672, 512)
    assert working_size(PRESETS["birefnet-lite"], (3000, 4000)) == (1024, 1024)


def test_the_input_tensor_is_normalised_nchw_float32():
    s = FakeSession()
    m = OnnxMatter(s, PRESETS["modnet"])
    white = Image.new("RGB", (64, 64), (255, 255, 255))
    m.alpha(white)
    x = s.seen[0]
    assert x.dtype == np.float32 and x.shape == (1, 3, 512, 512)
    assert np.allclose(x, 1.0)  # (1 - 0.5) / 0.5
    s2 = FakeSession(logit=True)
    OnnxMatter(s2, PRESETS["birefnet-lite"]).alpha(Image.new("RGB", (64, 64), (0, 0, 0)))
    assert np.allclose(s2.seen[0][0, 0], -0.485 / 0.229, atol=1e-5)


@pytest.mark.parametrize("preset,logit", [("modnet", False), ("birefnet-lite", True)])
def test_the_matte_comes_back_at_the_photos_size_and_cuts_it_out_unaltered(preset, logit):
    photo = _photo()
    matter = OnnxMatter(FakeSession(logit=logit), PRESETS[preset])
    alpha = matter.alpha(photo)
    assert alpha.mode == "L" and alpha.size == photo.size
    assert alpha.getpixel((5, 5)) == 0 and alpha.getpixel((300, 700)) == 255
    out, check = studio(photo, matter)
    assert check.ok and check.altered == 0
    assert out.getpixel((300, 700)) == photo.getpixel((300, 700))


def test_the_bench_times_each_photo_and_saves_the_studio_image(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(OnnxMatter, "load", classmethod(lambda cls, *a, **k: cls(FakeSession(), PRESETS["modnet"])))
    photo = tmp_path / "front.jpg"
    _photo().save(photo)
    assert (
        bench.main(["--model", "x.onnx", "--preset", "modnet", "--runs", "3", "--out", str(tmp_path / "o"), str(photo)])
        == 0
    )
    out = capsys.readouterr().out
    assert "front.jpg 600x800: model median" in out and "coverage" in out
    assert (tmp_path / "o" / "front-modnet.png").stat().st_mode & 0o777 == 0o600
    assert bench.p95([1, 2, 3, 4, 100]) == 100
