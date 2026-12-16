"""Synthetic two-panel estimate for the offline cloth experiment. Coordinates are millimetres."""

from dataclasses import asdict, dataclass
import json

Point = tuple[float, float]


@dataclass(frozen=True)
class Edge:
    start: Point
    end: Point
    control: Point | None = None

    def at(self, t: float) -> Point:
        if not 0 <= t <= 1:
            raise ValueError("edge parameter outside [0, 1]")
        x, y = self.start
        u, v = self.end
        if self.control is None:
            return x + t * (u - x), y + t * (v - y)
        cx, cy = self.control
        s = 1 - t
        return s * s * x + 2 * s * t * cx + t * t * u, s * s * y + 2 * s * t * cy + t * t * v


@dataclass(frozen=True)
class Span:
    panel: str
    edge: str
    start: float = 0
    end: float = 1

    def __post_init__(self):
        if not (0 <= self.start <= 1 and 0 <= self.end <= 1 and self.start != self.end):
            raise ValueError("a seam needs a non-empty span within [0, 1]")


@dataclass(frozen=True)
class Pin:
    panel: str
    edge: str
    t: float
    anchor: str


@dataclass(frozen=True)
class Pattern:
    panels: dict[str, dict[str, Edge]]
    seams: list[tuple[Span, Span]]
    elastic: list[tuple[Span, float]]  # rest length as a fraction of the span's length
    pins: list[Pin]
    units: str = "mm"

    def sample(self, span: Span, segments: int) -> list[Point]:
        """Sample paired spans with the same segment count to get corresponding stitch points."""
        if segments < 1:
            raise ValueError("at least one segment is required")
        edge = self.panels[span.panel][span.edge]
        return [edge.at(span.start + (span.end - span.start) * i / segments) for i in range(segments + 1)]


def _panel(half_width, drop):
    # Both panels face the same direction in the flat pattern. Start at the lower left.
    w = half_width
    cuff = w + 170
    return {
        "hem": Edge((-w, 0), (w, 0)),
        "right_side": Edge((w, 0), (w, 460)),
        "right_underarm": Edge((w, 460), (cuff, 400)),
        "right_cuff": Edge((cuff, 400), (cuff, 620)),
        "right_shoulder": Edge((cuff, 620), (90, 680)),
        "neck": Edge((90, 680), (-90, 680), (0, 680 - 2 * drop)),
        "left_shoulder": Edge((-90, 680), (-cuff, 620)),
        "left_cuff": Edge((-cuff, 620), (-cuff, 400)),
        "left_underarm": Edge((-cuff, 400), (-w, 460)),
        "left_side": Edge((-w, 460), (-w, 0)),
    }


def estimate(size: str) -> Pattern:
    """Use the synthetic chest measurements from assets/blender/shirt.py."""
    girth = {"M": 960, "L": 1040}[size]
    panels = {"front": _panel(girth / 4, 70), "back": _panel(girth / 4, 20)}
    seams = []
    pins = []
    for side in ("left", "right"):
        # Leave the bottom tenth of each side open as a vent.
        start, end = (0.1, 1) if side == "right" else (0, 0.9)
        for part, a, b in (("side", start, end), ("underarm", 0, 1), ("shoulder", 0, 1)):
            edge = f"{side}_{part}"
            seams.append((Span("front", edge, a, b), Span("back", edge, a, b)))
        pins.append(Pin("front", f"{side}_shoulder", 0 if side == "left" else 1, f"{side}_neck"))
    return Pattern(panels, seams, [(Span(name, "neck"), 0.95) for name in panels], pins)


if __name__ == "__main__":
    print(json.dumps(asdict(estimate("M")), allow_nan=False))
