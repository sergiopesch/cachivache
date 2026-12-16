"""A synthetic T-shirt can be sampled at different resolutions without moving the seams."""

from dataclasses import asdict
import json
from pathlib import Path

import pytest


@pytest.fixture
def shirt(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "gpu-worker"))
    import shirt_pattern

    return shirt_pattern


@pytest.mark.parametrize("size, chest", [("M", 960), ("L", 1040)])
def test_panels_and_anchors(shirt, size, chest):
    pattern = shirt.estimate(size)
    data = json.loads(json.dumps(asdict(pattern), allow_nan=False))
    assert data["units"] == "mm"
    assert set(data["panels"]) == {"front", "back"}
    for panel in pattern.panels.values():
        edges = list(panel.values())
        assert all(a.end == b.start for a, b in zip(edges, edges[1:] + edges[:1], strict=True))
        assert panel["hem"].end[0] - panel["hem"].start[0] == chest / 2
    anchors = {p.anchor: pattern.panels[p.panel][p.edge].at(p.t) for p in pattern.pins}
    assert anchors == {"left_neck": (-90, 680), "right_neck": (90, 680)}
    assert {span.panel for span, _ in pattern.elastic} == {"front", "back"}
    for span, ratio in pattern.elastic:
        assert span.edge == "neck" and ratio == 0.95
        midpoint = (0, 610 if span.panel == "front" else 660)
        for count in (4, 32):
            assert pattern.sample(span, count)[count // 2] == midpoint


@pytest.mark.parametrize("size", ["M", "L"])
def test_remeshing_keeps_stitch_pairs_and_vents(shirt, size):
    pattern = shirt.estimate(size)
    assert len(pattern.seams) == 6
    for a, b in pattern.seams:
        assert (a.panel, b.panel) == ("front", "back")
        assert a.edge == b.edge
        coarse = pattern.sample(a, 4)
        fine = pattern.sample(a, 32)
        assert coarse == fine[::8]
        assert fine == pattern.sample(b, 32)
        if a.edge.endswith("_side"):
            assert sorted([coarse[0][1], coarse[-1][1]]) == pytest.approx([46, 460])
        else:
            assert a.edge.endswith(("_underarm", "_shoulder"))


def test_span_direction_and_invalid_inputs(shirt):
    pattern = shirt.estimate("M")
    assert pattern.sample(shirt.Span("front", "hem", 1, 0), 1) == [(240, 0), (-240, 0)]
    for start, end in ((0, 0), (-1, 1), (0, 1.1), (float("nan"), 1)):
        with pytest.raises(ValueError):
            shirt.Span("front", "hem", start, end)
    with pytest.raises(ValueError):
        pattern.sample(shirt.Span("front", "hem"), 0)
