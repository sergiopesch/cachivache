# Synthetic T-shirt fixture

This offline experiment for [#181](https://github.com/sergiopesch/cachivache/issues/181)
checks whether two sizes of the same T-shirt keep their measurements and seams
when built as Blender meshes. It uses no product images or personal measurements.
See [ADR 0004](../../project/decisions/0004-wardrobe-demo.md) for the planned drape.

## Reproduce the check

From the repository root with Blender 4.3.2 installed, run

```sh
blender -b --factory-startup --offline-mode -t 2 --python-exit-code 1 \
  -P assets/blender/shirt.py -- --check --runs 20
```

Each run builds both sizes in metres, checks them and frees the meshes.
To inspect them, run `shirt.py` from Blender's scripting workspace in an
empty scene without `--check`. It adds both shirts side by side without saving.

The front and back share vertices along the side, shoulder and sleeve seams.
Each mesh has 1,906 vertices and 1,856 quads. The check counts four openings
(neck, cuffs and hem), checks edge winding and face area, looks for intersections
between faces without shared vertices and checks the two UV regions. The panel
grid gives a repeatable UV layout. It can stretch a print near the shoulders.

## What the numbers mean

Chest ease is the length of a ring of mesh edges just below the sleeves minus
a synthetic 98 cm chest circumference. Both shirts are 68 cm long.

| Size | Measured chest | Chest ease |
| --- | ---: | ---: |
| M | 96 cm | −2 cm |
| L | 104 cm | +6 cm |

The smaller shirt would need to stretch around that chest. The larger has
6 cm to spare. These static measurements cannot predict pressure, folds or
clipping during a walk. The torso is an ellipse with straight sides. A real
pattern, fabric properties, body mesh and a solver are still needed for a fit map.

Across 40 meshes on the cloud CPU, generation took 18.34 ms median and
36.97 ms p95 per shirt. Validation took 20.58 ms median and 29.16 ms p95.
The timings exclude Blender start-up and mesh disposal. No paid API or GPU
was used. The cost of estimating and draping a shop garment remains unmeasured.

## Could the clothes worn during capture show through?

For the first avatar trial, start with a fitted base layer. The synthetic
chest check below shows why testing only the centre of each avatar point
can miss visible overlap. It informs the capture choice in
[ADR 0004](../../project/decisions/0004-wardrobe-demo.md) for
[#180](https://github.com/sergiopesch/cachivache/issues/180) and
[#181](https://github.com/sergiopesch/cachivache/issues/181).

Run the experiment from the repository root in Blender 4.3.2.

```sh
blender -b --factory-startup --offline-mode -t 2 --python-exit-code 1 \
  -P assets/blender/clearance.py
```

The script reads each shirt's 48 chest edges, then scales a copy of the
ring to the same 98 cm body. At each body edge midpoint it places a sample
a fixed distance outwards to represent capture clothing. Each sample covers
a disc of radius 3 mm, a simplified model of a Gaussian splat cut off at
three standard deviations. For a convex ring the whole disc fits only if
its centre is at least that radius inside every edge.

The medium shirt already intersects the body at all 48 samples. A solver
would need to stretch the fabric before testing visual overlap. The large
shirt leaves 7.94 to 10.99 mm of space at the sampled points.

| Capture layer offset, size L | Centres outside | Discs protruding |
| --- | ---: | ---: |
| 1 mm | 0 of 48 | 0 of 48 |
| 7 mm | 0 of 48 | 32 of 48 |
| 15 mm | 48 of 48 | 48 of 48 |

At 7 mm, discarding only points whose centres cross the shirt would keep
all 32 protruding discs. Removing all protruding discs could leave gaps.
Before choosing a filter, check the avatar from several angles during a
walk, especially at sleeves and necklines.

These are hypothetical offsets and equally counted edge samples in one
cross-section. They do not measure visible area, a real avatar's splat
shapes, garment stretch or motion. No capture, renderer or GPU was used.
Building and checking both meshes together took 50.17 ms median and
65.56 ms p95 over 20 runs on the cloud CPU, excluding Blender start-up.

## Does a fold look like stretch?

Run the calibration with Blender 4.3.2 and its Python environment (NumPy
2.2.4 here). It creates the shirts in memory and discards them.

```sh
blender -b --factory-startup --offline-mode -t 2 --python-exit-code 1 \
  -P assets/blender/stretch.py
```

The script measures the chest ring of each shirt. It expands the top
strip of the torso just enough to clear a 98 cm circumference, leaving
any spare fabric alone. This imposed displacement tapers to zero at the
hem. The calculation uses the original 3D triangles as the reference
because the UV layout can distort lengths.

For each of 2,016 torso triangles, the two singular values of the map
from its original plane to its new edges give the largest and smallest
length ratios. A ratio of one means unchanged length. A right-angle
fold preserved both ratios. A shear that preserved area still registered
extension in one direction and compression in the other.

| Size | Extension around chest | Vertical extension at chest | Map median / p95 |
| --- | ---: | ---: | ---: |
| M | 2.083% | 0% | 7.07 / 7.82 ms |
| L | 0% | 0% | 6.89 / 7.27 ms |

All 96 chest triangles matched the expected ratios. Times cover 20 CPU
runs per size, excluding mesh generation. No paid service was used.
Zero stretch alone cannot distinguish a close fit from the 6 cm of
spare fabric here. A fit map still needs the distance to the body and
a simulated drape. This check cannot predict pressure or comfort.
