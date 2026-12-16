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

## Capture clothing

Codex is checking whether a fitted or loose capture layer can show through
the synthetic shirt at chest height on `agent/codex/capture-clearance`
([#181](https://github.com/sergiopesch/cachivache/issues/181), ADR 0004).
