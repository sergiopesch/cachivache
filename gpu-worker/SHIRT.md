# Synthetic T-shirt pattern

Run `.venv/bin/python gpu-worker/shirt_pattern.py` from the repository root
to print the medium fixture as JSON. Use `estimate("L")` for the large.
Both use the synthetic chest measurements from the
[Blender fixture](../assets/blender/shirt.py), 960 and 1,040 mm. This
experiment tests the pattern format for #227. It does not infer dimensions
from product images or run a cloth solver.

## Reading a pattern

- `units` is `mm`. The front and back panels lie flat in the same orientation
  with the origin at the centre of the hem, x rightwards and y upwards.
- `panels[panel][edge]` names a line with `start` and `end` points. A non-null
  `control` adds a quadratic Bézier control point. The front neckline drops
  70 mm at its centre and the back drops 20 mm.
- `seams` pairs directed spans. Each span names a panel, an edge and two
  parameters in [0, 1]. Match equal fractions of the two spans, reversing
  direction if a span runs from 1 to 0. Both panels here use the same edge
  direction. The six seams join the shoulders, underarms and sides, leaving
  the lower 46 mm of each side open. The hem, neck and cuffs stay open.
- `elastic` pairs a span with its rest length divided by its cut length.
  Both neck edges use a synthetic ratio of 0.95.
- `pins` names each shoulder anchor and its panel, edge and parameter `t`.
  A solver would supply the corresponding 3D positions.

Run `.venv/bin/python -m pytest tests/test_shirt_pattern.py` to compare
each seam at four and 32 segments. Every eighth point on the finer seam
matches a point on the coarser one in both sizes. Spacing is uniform in the
curve parameter. Curved edges may need arc-length sampling for a real drape.
